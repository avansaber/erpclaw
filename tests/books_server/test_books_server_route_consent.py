"""Real books go to a hosted model only with the owner's consent for that route.

On real books (no test or demo mark), a request from a route with no live
consent gets no books data. The server makes the consent card itself and
answers card_waits with waits_for "you" and no link (the person gets the card
from the chat program's own check). Only a signed-in owner
with manage_secrets approves it on the page. After approval the same route
reads; another route gets its own consent card. A request with no route is
the unknown route. Marked books need no consent. The route comes only from
the request data, never from a tool argument.
"""
from __future__ import annotations

import asyncio
import json

import pytest
from mcp import Client
from sqlalchemy import delete, select

from erpclaw_books_server import cards as cards_mod
from erpclaw_books_server import tools as tools_mod
from erpclaw_core import administration, door, db
from erpclaw_core import models as m
from erpclaw_core.db import DEMO_MARK, EVAL_MARK
from erpclaw_core.hosted_consent import (consent_matches_route, live_consent,
                                          route_fields, route_for_request)
from test_books_server_helpers import build_open, conv_id, meta, tool_payload

ADDRESS = "models.example.test:443"
MUSE_ADDRESS = "api.meta.ai:443"
MUSE_ROUTE = "muse/muse-spark-1.3"
MUSE_OTHER = "muse/muse-spark-1.3-contributor"
ANTHROPIC_ROUTE = "anthropic/claude-sonnet-5-5"
OPENROUTER_ROUTE = "openrouter/qwen/qwen3.5-9b"


def _unmark(engine):
    with engine.begin() as conn:
        conn.execute(delete(db.owner).where(
            db.owner.c.mark.in_([DEMO_MARK, EVAL_MARK])))
    assert door.books_marked(engine) is False


def _route_meta(session_id: str, route: str | None) -> dict:
    out = dict(meta(session_id))
    out["erpclaw/endpoint"] = MUSE_ADDRESS if (route or "").startswith("muse/") else ADDRESS
    if route is not None:
        out["erpclaw/route"] = route
    return out


async def _call(app, method, path, body=None, cookies=None):
    messages: list = []
    raw = b"" if body is None else json.dumps(body).encode()
    hdrs = [(b"content-type", b"application/json"),
            (b"content-length", str(len(raw)).encode())]
    if cookies:
        cookie_str = "; ".join(f"{k}={v}" for k, v in cookies.items() if v is not None)
        if cookie_str:
            hdrs.append((b"cookie", cookie_str.encode()))
    scope = {"type": "http", "http_version": "1.1", "method": method, "scheme": "http",
             "path": path, "raw_path": path.encode(), "query_string": b"",
             "headers": hdrs, "client": ("testclient", 50000), "server": ("testserver", 80)}

    async def receive():
        nonlocal raw
        chunk, raw = raw, b""
        return {"type": "http.request", "body": chunk, "more_body": False}

    async def send(message):
        messages.append(message)

    await app(scope, receive, send)
    status = next(item["status"] for item in messages if item["type"] == "http.response.start")
    headers = []
    for item in messages:
        if item["type"] == "http.response.start":
            headers = item.get("headers", [])
    payload = b"".join(item.get("body", b"") for item in messages
                       if item["type"] == "http.response.body")
    return status, headers, payload


def _cookies(set_cookies):
    out: dict[str, str] = {}
    for line in set_cookies:
        first = line.split(";", 1)[0].strip()
        if "=" in first:
            name, value = first.split("=", 1)
            out[name] = value.strip('"')
    return out


async def _sign_in_owner(engine, app):
    with engine.begin() as conn:
        code = administration.mint_sign_in_code(conn, "owner", "owner")
    status, headers, payload = await _call(
        app, "POST", "/api/sign-in", {"name": "owner", "code": code})
    assert status == 200, payload.decode()
    set_cookies = [v.decode() for k, v in headers if k.decode().lower() == "set-cookie"]
    cookies = _cookies(set_cookies)
    assert "erpclaw_session" in cookies and "erpclaw_csrf" in cookies
    return cookies


async def _approve_on_page(app, cookies, token):
    status, _, payload = await _call(app, "GET", f"/api/cards/{token}", None, cookies)
    assert status == 200, payload.decode()
    shown = json.loads(payload.decode())
    assert shown["action"] == "consent_hosted_model"
    assert shown["approvable"] is True
    status, _, payload = await _call(
        app, "POST", f"/api/cards/{token}/yes",
        {"csrf": cookies["erpclaw_csrf"], "version": shown["version"]}, cookies)
    assert status == 200, payload.decode()
    answered = json.loads(payload.decode())
    assert answered["state"] == "posted", answered
    return answered


def _waiting_token(built, session_id: str) -> str:
    """The page token of the card that waits in this conversation: the gate's
    answer to the model holds no link, so the test reads the card itself."""
    card = built.store.newest_for(conv_id(session_id), cards_mod.utcnow())
    assert card is not None and card.state == "waits"
    return card.page_token


def _company_id(engine):
    with engine.connect() as conn:
        return conn.execute(select(m.company.c.id)).scalar_one()


def test_real_books_new_route_gets_consent_card_and_no_data(engine, monkeypatch):
    monkeypatch.delenv("ERPCLAW_TODAY", raising=False)
    _unmark(engine)

    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner, open_page=False)
        async with Client(built.mcp_server, mode="legacy") as client:
            out = tool_payload(await client.call_tool(
                "get_metric", {"metric": "receivables"},
                meta=_route_meta("s-new", MUSE_ROUTE)))
        assert out["kind"] == "card_waits", out
        assert out["waits_for"] == "you" and "link" not in out, out
        assert out["action"] == "consent_hosted_model"
        blob = json.dumps(out)
        assert "4870" not in blob and "585.00" not in blob and "INV-" not in blob
        card = built.store.newest_for(conv_id("s-new"), cards_mod.utcnow())
        assert card is not None and card.action == "consent_hosted_model"
        fields = card.card["fields"]
        assert fields["provider"] == "muse" and fields["model_id"] == "muse-spark-1.3"
        assert fields["profile_name"] == "muse"
        expected = route_fields("muse", "muse", "muse-spark-1.3", "api.meta.ai")
        assert fields["route_digest"] == expected["route_digest"]
        assert "card_id" not in blob and "digest" not in blob
        with engine.connect() as conn:
            assert live_consent(conn, _company_id(engine), fields) is None

    asyncio.run(scenario())


def test_after_owner_approval_same_route_reads(engine, monkeypatch):
    monkeypatch.delenv("ERPCLAW_TODAY", raising=False)
    _unmark(engine)

    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner, open_page=False)
        async with Client(built.mcp_server, mode="legacy") as client:
            out = tool_payload(await client.call_tool(
                "get_metric", {"metric": "receivables"},
                meta=_route_meta("s-ok", ANTHROPIC_ROUTE)))
            assert out["kind"] == "card_waits"
            token = _waiting_token(built, "s-ok")
            cookies = await _sign_in_owner(engine, built.app)
            await _approve_on_page(built.app, cookies, token)
            again = tool_payload(await client.call_tool(
                "get_metric", {"metric": "receivables"},
                meta=_route_meta("s-ok", ANTHROPIC_ROUTE)))
        assert again["kind"] == "read", again
        assert again["data"]["value"] == "4870.00"
        with engine.connect() as conn:
            consent = live_consent(conn, _company_id(engine), route_for_request("anthropic", "claude-sonnet-5-5", endpoint=ADDRESS))
            assert consent is not None
            assert consent_matches_route(
                consent, route_for_request("anthropic", "claude-sonnet-5-5", endpoint=ADDRESS))

    asyncio.run(scenario())


def test_another_route_gets_own_consent_card(engine, monkeypatch):
    monkeypatch.delenv("ERPCLAW_TODAY", raising=False)
    _unmark(engine)

    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner, open_page=False)
        async with Client(built.mcp_server, mode="legacy") as client:
            first = tool_payload(await client.call_tool(
                "get_metric", {"metric": "receivables"},
                meta=_route_meta("s-a", MUSE_ROUTE)))
            second = tool_payload(await client.call_tool(
                "get_metric", {"metric": "receivables"},
                meta=_route_meta("s-b", MUSE_OTHER)))
            assert first["kind"] == "card_waits" and second["kind"] == "card_waits"
            assert "link" not in first and "link" not in second
            card_a = built.store.newest_for(conv_id("s-a"), cards_mod.utcnow())
            card_b = built.store.newest_for(conv_id("s-b"), cards_mod.utcnow())
            assert card_a.card_id != card_b.card_id
            assert card_a.card["fields"]["model_id"] == "muse-spark-1.3"
            assert card_b.card["fields"]["model_id"] == "muse-spark-1.3-contributor"
            cookies = await _sign_in_owner(engine, built.app)
            await _approve_on_page(built.app, cookies, card_a.page_token)
            reads = tool_payload(await client.call_tool(
                "get_metric", {"metric": "receivables"},
                meta=_route_meta("s-a", MUSE_ROUTE)))
            assert reads["kind"] == "read", reads
            still = tool_payload(await client.call_tool(
                "get_metric", {"metric": "receivables"},
                meta=_route_meta("s-b", MUSE_OTHER)))
            assert still["kind"] == "card_waits", still
            assert still["action"] == "consent_hosted_model"

    asyncio.run(scenario())


def test_request_with_no_route_is_refused_with_no_consent_card(engine, monkeypatch):
    monkeypatch.delenv("ERPCLAW_TODAY", raising=False)
    _unmark(engine)

    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner, open_page=False)
        async with Client(built.mcp_server, mode="legacy") as client:
            out = tool_payload(await client.call_tool(
                "get_metric", {"metric": "receivables"}, meta=meta("s-unknown")))
            assert out["kind"] == "refusal" and out["code"] == "route_unknown", out
            assert out["text"] == ("The chat program did not name its model, "
                                   "so the books cannot answer."), out
            assert "link" not in out and "4870" not in json.dumps(out), out
            assert [c for c in built.store._cards.values()
                    if c.action == "consent_hosted_model"] == []
            with engine.connect() as conn:
                assert conn.execute(select(m.approval.c.id).where(
                    m.approval.c.contract == "consent_hosted_model")).first() is None
            other = tool_payload(await client.call_tool(
                "get_metric", {"metric": "receivables"},
                meta=_route_meta("s-unknown", MUSE_ROUTE)))
            assert other["kind"] == "card_waits", other
            assert other["action"] == "consent_hosted_model", other

    asyncio.run(scenario())


def test_marked_books_need_no_consent(engine):
    assert door.books_marked(engine) is True

    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner, open_page=True)
        async with Client(built.mcp_server, mode="legacy") as client:
            for session, route in (("s-marked-none", None),
                                   ("s-marked-muse", MUSE_ROUTE),
                                   ("s-marked-openrouter", OPENROUTER_ROUTE)):
                out = tool_payload(await client.call_tool(
                    "get_metric", {"metric": "receivables"},
                    meta=_route_meta(session, route)))
                assert out["kind"] == "read", (route, out)
        assert [c for c in built.store._cards.values()
                if c.action == "consent_hosted_model"] == []

    asyncio.run(scenario())


def test_tool_arguments_naming_another_route_change_nothing(engine, monkeypatch):
    monkeypatch.delenv("ERPCLAW_TODAY", raising=False)
    _unmark(engine)

    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner, open_page=False)
        evil = {"metric": "receivables", "provider": "evil", "model_id": "evil-model"}
        async with Client(built.mcp_server, mode="legacy") as client:
            out = tool_payload(await client.call_tool(
                "get_metric", dict(evil), meta=_route_meta("s-evil", MUSE_ROUTE)))
            assert out["kind"] == "card_waits" and out["action"] == "consent_hosted_model"
            card = built.store.newest_for(conv_id("s-evil"), cards_mod.utcnow())
            fields = card.card["fields"]
            assert fields["provider"] == "muse" and fields["model_id"] == "muse-spark-1.3"
            assert "evil" not in json.dumps(fields)
            with engine.connect() as conn:
                assert live_consent(conn, _company_id(engine), fields) is None
            cookies = await _sign_in_owner(engine, built.app)
            await _approve_on_page(built.app, cookies, card.page_token)
            refused = tool_payload(await client.call_tool(
                "get_metric", dict(evil), meta=_route_meta("s-evil", MUSE_ROUTE)))
            assert refused["kind"] == "refusal", refused
            assert refused["code"] == "invalid_field"
            direct = tool_payload(await client.call_tool(
                "consent_hosted_model",
                dict(route_for_request("evil", "evil-model", endpoint=ADDRESS)),
                meta=_route_meta("s-evil", MUSE_ROUTE)))
            assert direct["kind"] == "nothing_fits", direct
        with engine.connect() as conn:
            consent = live_consent(conn, _company_id(engine), fields)
            assert consent is not None and consent["provider"] == "muse"
            assert not consent_matches_route(
                consent, route_for_request("evil", "evil-model", endpoint=ADDRESS))

    asyncio.run(scenario())


def test_route_reads_meta_then_headers():
    assert tools_mod.route_from_meta({"erpclaw/route": "anthropic/claude-sonnet-5-5"}) == (
        "anthropic", "claude-sonnet-5-5")
    assert tools_mod.route_from_meta(
        {"erpclaw/provider": "openrouter", "erpclaw/model": "qwen/qwen3.5-9b"}) == (
        "openrouter", "qwen/qwen3.5-9b")
    assert tools_mod.route_from_meta({"erpclaw/route": "no-slash"}) == (None, None)
    assert tools_mod.route_from_meta({}) == (None, None)
    assert tools_mod.route_from_meta(None) == (None, None)
    assert tools_mod.route_from_headers({"x-erpclaw-route": "a/b"}) == ("a", "b")
    assert tools_mod.route_from_headers(
        {"X-ERPCLAW-PROVIDER": "a", "X-erpclaw-model": "b"}) == ("a", "b")

    class _Ctx:
        def __init__(self, meta_value, headers):
            self.meta = meta_value
            self.request = type("R", (), {"headers": headers})()

    assert tools_mod.route_from_ctx(_Ctx({"erpclaw/route": "a/b"}, None)) == ("a", "b")
    assert tools_mod.route_from_ctx(
        _Ctx({}, {"x-erpclaw-route": "c/d"})) == ("c", "d")
    assert tools_mod.route_from_ctx(_Ctx({}, None)) == (None, None)


@pytest.mark.postgres_only("roles and grants")
def test_only_owner_with_manage_secrets_approves_consent(engine, monkeypatch):
    monkeypatch.delenv("ERPCLAW_TODAY", raising=False)
    _unmark(engine)
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        administration.add_principal(
            conn, "Mgr", ["view", "draft", "approve", "post"], [cid])

    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner, open_page=False)
        async with Client(built.mcp_server, mode="legacy") as client:
            out = tool_payload(await client.call_tool(
                "get_metric", {"metric": "receivables"},
                meta=_route_meta("s-rights", MUSE_ROUTE)))
            assert out["kind"] == "card_waits" and "link" not in out, out
            token = _waiting_token(built, "s-rights")
        with engine.begin() as conn:
            code = administration.mint_sign_in_code(conn, "Mgr", "owner")
        status, headers, payload = await _call(
            built.app, "POST", "/api/sign-in", {"name": "Mgr", "code": code})
        assert status == 200
        set_cookies = [v.decode() for k, v in headers if k.decode().lower() == "set-cookie"]
        cookies = _cookies(set_cookies)
        status, _, payload = await _call(
            built.app, "GET", f"/api/cards/{token}", None, cookies)
        assert status == 200
        assert json.loads(payload.decode())["approvable"] is False

    asyncio.run(scenario())


@pytest.mark.parametrize("route", [MUSE_ROUTE, ANTHROPIC_ROUTE, OPENROUTER_ROUTE])
def test_consent_card_holds_no_books_data(engine, monkeypatch, route):
    monkeypatch.delenv("ERPCLAW_TODAY", raising=False)
    _unmark(engine)

    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner, open_page=False)
        async with Client(built.mcp_server, mode="legacy") as client:
            out = tool_payload(await client.call_tool(
                "get_metric", {"metric": "receivables"},
                meta=_route_meta("s-nodata", route)))
        assert out["kind"] == "card_waits"
        from consent_no_figures import assert_no_books_figures
        blob = json.dumps(out)
        for secret in ("card_id", "digest"):
            assert secret not in blob, (route, secret)
        assert_no_books_figures(out, ("4870", "3170", "1340", "360", "INV-"), route=route)
        card = built.store.newest_for(conv_id("s-nodata"), cards_mod.utcnow())
        assert_no_books_figures(card.card, ("4870", "3170", "INV-2026"), route=route)

    asyncio.run(scenario())


@pytest.mark.parametrize(("route", "provider", "model"), [
    ("openai/gpt-5.4-mini", "OpenAI", "GPT-5.4 mini"),
    ("google/gemini-3.5-flash", "Google", "Gemini 3.5 Flash"),
    ("xai/grok-4.3", "xAI", "Grok 4.3"),
    ("ollama-cloud/gemma4:31b", "Ollama Cloud", "Gemma 4 31B"),
    ("ollama-local/gpt-oss:20b", "Ollama", "gpt-oss:20b"),
], ids=["openai", "gemini", "grok", "ollama-cloud", "ollama-local"])
def test_named_routes_show_the_provider_before_books_answers(engine, monkeypatch, route, provider, model):
    """Test 2 follows route metadata from the preflight check to the read and consent page."""
    from erpclaw_core.hosted_consent import paragraph

    monkeypatch.delenv("ERPCLAW_TODAY", raising=False)
    _unmark(engine)

    async def scenario():
        built = build_open(engine, door.person(engine), open_page=False)
        async with Client(built.mcp_server, mode="legacy") as client:
            async def read(asked_route):
                return tool_payload(await client.call_tool(
                    "get_metric", {"metric": "receivables"}, meta=_route_meta("named", asked_route)))

            first = await read(route)
            if route.startswith("ollama-local/"):
                # A route name alone gives neither the chat nor a tool permission.
                check = tool_payload(await client.call_tool(
                    tools_mod.CONSENT_CHECK_TOOL, {}, meta=_route_meta("named", route)))
                assert first["kind"] == check["kind"] == "card_waits"
                assert "runs on this computer" not in paragraph(route_for_request(*route.split("/", 1)))
                local = {**_route_meta("on-device", route), "erpclaw/keyless-loopback": "127.0.0.1"}
                assert tool_payload(await client.call_tool(tools_mod.CONSENT_CHECK_TOOL, {}, meta=local)
                                    ) == tools_mod.consent_live_result()
                answer = tool_payload(await client.call_tool("get_metric", {"metric": "receivables"}, meta=local))
                assert answer["kind"] == "read" and answer["data"]["value"] == "4870.00"
                assert built.store.newest_for(conv_id("on-device"), cards_mod.utcnow()) is None
                fields = route_fields("hosted", *route.split("/", 1), "127.0.0.1")
                words = paragraph(fields)
                assert f"{model} runs on this computer in {provider}" in words
                assert "approval rules" in words
                for invalid in ["127.0.0.1.example", True]:
                    held = tool_payload(await client.call_tool(
                        tools_mod.CONSENT_CHECK_TOOL, {}, meta={**local, "erpclaw/keyless-loopback": invalid}))
                    assert held["kind"] == "card_waits"

            assert first["kind"] == "card_waits" and "link" not in first
            assert "4870" not in json.dumps(first) and "data" not in first
            token = _waiting_token(built, "named")
            cookies = await _sign_in_owner(engine, built.app)
            status, _, payload = await _call(built.app, "GET", f"/api/cards/{token}", cookies=cookies)
            assert status == 200
            shown = json.loads(payload)
            assert f"{model} from {provider}" in json.dumps(shown, ensure_ascii=False)
            await _approve_on_page(built.app, cookies, token)
            again = await read(route)
            assert again["kind"] == "read" and again["data"]["value"] == "4870.00"
            provider_id, model_id = route.split("/", 1)
            other = await read(f"{provider_id}/{model_id}-other")
            assert other["kind"] == "card_waits" and "data" not in other

    asyncio.run(scenario())
