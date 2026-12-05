"""The page route serves a purchase order's PDF through the hub registry.

The route renders the same model the mail stores: before the first send
its bytes equal the mailed file's, and after the send they carry the copy
mark. An unknown number answers 404.
"""
from __future__ import annotations

import asyncio
import hashlib
import json

from sqlalchemy import select

from erpclaw_books_server.app import build_app
from erpclaw_books_server.settings import Settings
from erpclaw_core import administration, door
from erpclaw_core import models as m

TODAY = "2026-11-15"


def _build(engine, person, **overrides):
    from erpclaw_core.approvals import VALID_FOR

    validity = overrides.pop("valid_for", VALID_FOR)
    values = {"listen": "127.0.0.1:8001", "host": "127.0.0.1", "port": 8001,
              "public_url": "http://127.0.0.1:8001", "tools": None,
              "link_request": "auto", "open_page": True}
    values.update(overrides)
    return build_app(engine, settings=Settings(**values),
                     person_resolver=lambda ctx: person, valid_for=validity)


def _play(eng, owner, action, fields):
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _mint(engine, name="owner"):
    with engine.begin() as conn:
        return administration.mint_sign_in_code(conn, name, "owner")


async def _call(app, method, path, cookies=None):
    messages: list = []
    hdrs = [(b"content-length", b"0")]
    if cookies:
        cookie_str = "; ".join(f"{k}={v}" for k, v in cookies.items() if v is not None)
        if cookie_str:
            hdrs.append((b"cookie", cookie_str.encode()))
    scope = {"type": "http", "http_version": "1.1", "method": method, "scheme": "http",
             "path": path, "raw_path": path.encode(), "query_string": b"",
             "headers": hdrs, "client": ("testclient", 50000), "server": ("testserver", 80)}

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        messages.append(message)

    await app(scope, receive, send)
    status = next(item["status"] for item in messages if item["type"] == "http.response.start")
    answered = next(item.get("headers", []) for item in messages
                    if item["type"] == "http.response.start")
    payload = b"".join(item.get("body", b"") for item in messages
                       if item["type"] == "http.response.body")
    hdr_dict = {key.decode().lower(): value.decode() for key, value in answered
                if key.decode().lower() != "set-cookie"}
    return status, hdr_dict, payload


async def _sign_in(app, engine, name):
    code = _mint(engine, name)
    body = json.dumps({"name": name, "code": code}).encode()
    messages: list = []
    scope = {"type": "http", "http_version": "1.1", "method": "POST", "scheme": "http",
             "path": "/api/sign-in", "raw_path": b"/api/sign-in", "query_string": b"",
             "headers": [(b"content-type", b"application/json"),
                         (b"content-length", str(len(body)).encode())],
             "client": ("testclient", 50000), "server": ("testserver", 80)}

    async def receive(body=body):
        chunk, body = body, b""
        return {"type": "http.request", "body": chunk, "more_body": False}

    async def send(message):
        messages.append(message)

    await app(scope, receive, send)
    status = next(item["status"] for item in messages if item["type"] == "http.response.start")
    payload = b"".join(item.get("body", b"") for item in messages
                       if item["type"] == "http.response.body")
    assert status == 200, payload.decode()
    answered = next(item.get("headers", []) for item in messages
                    if item["type"] == "http.response.start")
    cookies = {}
    for key, value in answered:
        if key.decode().lower() != "set-cookie":
            continue
        first = value.decode().split(";", 1)[0].strip()
        if "=" in first:
            name, value = first.split("=", 1)
            cookies[name] = value.strip('"')
    assert "erpclaw_session" in cookies, cookies
    return cookies


def _stored(engine, number):
    from erpclaw_core.db import metadata

    with engine.connect() as conn:
        company = conn.execute(select(m.company.c.id)).scalar_one()
        table = metadata.tables["purchase_order"]
        row_id = conn.execute(select(table.c.id).where(
            table.c.company_id == company, table.c.number == number)).scalar_one()
        return [dict(r) for r in conn.execute(select(m.file_object).where(
            m.file_object.c.voucher_type == "purchase_order",
            m.file_object.c.voucher_id == row_id)).mappings()]


def _sha(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def test_route_serves_the_order_pdf(engine, monkeypatch):
    async def scenario():
        owner = door.person(engine)
        from erpclaw_core.common import company_ctx
        from erpclaw_core.masters import find_item, mark_stock_item

        with engine.begin() as conn:
            ctx = company_ctx(conn)
            item = find_item(ctx, "Copper Wire")
            if item["kind"] != "stock":
                mark_stock_item(ctx, item["id"])
        await asyncio.to_thread(
            _play, engine, owner, "add_supplier",
            {"name": "City Power", "email": "billing@citypower.example"})
        _, posted = await asyncio.to_thread(
            _play, engine, owner, "create_purchase_order",
            {"supplier": "City Power", "delivery_date": "2026-11-20",
             "lines": [{"item": "Copper Wire", "quantity": "4"}]})
        number = posted["data"]["number"]
        built = _build(engine, owner, open_page=False)
        cookies = await _sign_in(built.app, engine, "owner")
        first, headers, payload = await _call(
            built.app, "GET", f"/documents/{number}.pdf", cookies)
        assert first == 200, payload[:200]
        assert headers["content-type"] == "application/pdf"
        assert headers["content-disposition"] == f'inline; filename="Purchase-Order-{number}.pdf"'
        assert payload.startswith(b"%PDF-")
        again, _, same = await _call(built.app, "GET", f"/documents/{number}.pdf", cookies)
        assert again == 200 and same == payload
        await asyncio.to_thread(_play, engine, owner, "email_purchase_order", {"order": number})
        stored = await asyncio.to_thread(_stored, engine, number)
        assert len(stored) == 1
        assert stored[0]["sha256"] == _sha(payload)
        marked, _, changed = await _call(built.app, "GET", f"/documents/{number}.pdf", cookies)
        assert marked == 200 and changed != payload
        await asyncio.to_thread(_play, engine, owner, "email_purchase_order", {"order": number})
        again_stored = await asyncio.to_thread(_stored, engine, number)
        assert len(again_stored) == 2
        assert {row["sha256"] for row in again_stored} == {_sha(payload), _sha(changed)}

    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    asyncio.run(scenario())


def test_route_answers_404_for_an_unknown_number(engine):
    async def scenario():
        owner = door.person(engine)
        built = _build(engine, owner, open_page=False)
        cookies = await _sign_in(built.app, engine, "owner")
        status, _, payload = await _call(
            built.app, "GET", "/documents/PO-2026-00009.pdf", cookies)
        assert status == 404 and payload == b"Not found"

    asyncio.run(scenario())
