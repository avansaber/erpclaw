"""GET /documents/{number}.pdf serves the current PDF to a signed-in
person with the read right, and nothing is written to the database."""
from __future__ import annotations

import asyncio
import base64
import json

from sqlalchemy import select

from erpclaw_books_server.app import build_app
from erpclaw_books_server.settings import Settings
from erpclaw_core import administration, door
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id, now
from conftest import IS_SQLITE_RUN
from erpclaw_core.db import metadata, read_only
import pytest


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


def _people(engine):
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        if IS_SQLITE_RUN:  # file books refuse a second person at creation; seed the rows as setup
            for name, perms in (("Viewer", ["view"]), ("Nobody", [])):
                pid = new_id()
                conn.execute(m.principal.insert().values(
                    id=pid, name=name, kind="person", disabled=False, grants_version=1,
                    token_sha256=None, created_at=now()))
                for perm in perms:
                    conn.execute(m.principal_grant.insert().values(
                        principal_id=pid, company_id=cid, permission=perm))
        else:
            administration.add_principal(conn, "Viewer", ["view"], [cid])
            administration.add_principal(conn, "Nobody", [], [cid])
    return door.person(engine), door.person(engine, "Viewer"), door.person(engine, "Nobody")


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
    hdr_dict: dict[str, str] = {}
    set_cookies: list[str] = []
    for key, value in answered:
        name = key.decode().lower()
        if name == "set-cookie":
            set_cookies.append(value.decode())
        else:
            hdr_dict[name] = value.decode()
    return status, hdr_dict, set_cookies, payload


def _cookies(set_cookies):
    out: dict[str, str] = {}
    for line in set_cookies:
        first = line.split(";", 1)[0].strip()
        if "=" in first:
            name, value = first.split("=", 1)
            out[name] = value.strip('"')
    return out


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
    cookies = _cookies([v.decode() for k, v in answered if k.decode().lower() == "set-cookie"])
    assert "erpclaw_session" in cookies, cookies
    return cookies


def _rendered(engine, number: str) -> bytes:
    import erpclaw_sales_documents.documents as documents

    with read_only(engine) as conn:
        out = documents.render_pdf_fn(company_ctx(conn), documents.RenderPdfIn(number=number))
    return base64.b64decode(out["pdf"])


def _counts(engine) -> dict:
    from sqlalchemy import inspect

    with engine.connect() as conn:
        present = set(inspect(conn).get_table_names())
        return {name: len(conn.execute(select(table)).all())
                for name, table in metadata.tables.items() if name in present}


@pytest.mark.postgres_only("roles and grants")
def test_signed_in_person_gets_the_pdf_and_nothing_is_written(engine):
    async def scenario():
        owner, _, _ = _people(engine)
        built = _build(engine, owner, open_page=False)
        cookies = await _sign_in(built.app, engine, "owner")
        before = await asyncio.to_thread(_counts, engine)
        status, hdrs, _, payload = await _call(
            built.app, "GET", "/documents/INV-2025-00001.pdf", cookies)
        assert status == 200
        assert hdrs["content-type"] == "application/pdf"
        assert hdrs["content-disposition"] == 'inline; filename="Invoice-INV-2025-00001.pdf"'
        assert payload == await asyncio.to_thread(_rendered, engine, "INV-2025-00001")
        assert payload.startswith(b"%PDF-")
        assert await asyncio.to_thread(_counts, engine) == before

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_signed_out_and_no_view_get_no_pdf(engine):
    async def scenario():
        owner, _, _ = _people(engine)
        built = _build(engine, owner, open_page=False)
        status, _, _, payload = await _call(built.app, "GET", "/documents/INV-2025-00001.pdf")
        assert status == 401
        assert json.loads(payload.decode()) == {"error": "sign_in_needed"}
        viewer_cookies = await _sign_in(built.app, engine, "Viewer")
        status, _, _, payload = await _call(
            built.app, "GET", "/documents/INV-2025-00001.pdf", viewer_cookies)
        assert status == 200 and payload.startswith(b"%PDF-")
        nobody_cookies = await _sign_in(built.app, engine, "Nobody")
        status, _, _, payload = await _call(
            built.app, "GET", "/documents/INV-2025-00001.pdf", nobody_cookies)
        assert status == 403
        assert json.loads(payload.decode()) == {"error": "forbidden"}
        assert b"%PDF" not in payload

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_unknown_number_is_404_and_estimates_serve(engine):
    async def scenario():
        owner, _, _ = _people(engine)
        _, created = await asyncio.to_thread(
            _play, engine, owner, "create_estimate",
            {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "2"}]})
        number = created["data"]["number"]
        built = _build(engine, owner, open_page=False)
        cookies = await _sign_in(built.app, engine, "owner")
        status, hdrs, _, payload = await _call(built.app, "GET", f"/documents/{number}.pdf", cookies)
        assert status == 200
        assert hdrs["content-disposition"] == f'inline; filename="Quote-{number}.pdf"'
        assert payload == await asyncio.to_thread(_rendered, engine, number)
        status, _, _, payload = await _call(
            built.app, "GET", "/documents/INV-2026-99999.pdf", cookies)
        assert status == 404 and payload == b"Not found"

    asyncio.run(scenario())
