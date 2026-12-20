"""Download the export files from a page of the books server."""
from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timezone

from sqlalchemy import select

from erpclaw_core import administration, db, door
from erpclaw_core import models as m
from test_books_server_helpers import build_open
from conftest import IS_SQLITE_RUN
import pytest

INVOICE = {"customer": "Acme Corporation", "items": [{"item": "Copper Wire", "quantity": "2"}]}


def _make_bo(engine):
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        if IS_SQLITE_RUN:  # file books refuse a second person at creation; seed the row as setup
            from erpclaw_core.common import new_id, now

            pid = new_id()
            conn.execute(m.principal.insert().values(
                id=pid, name="Bo", kind="person", disabled=False, grants_version=1,
                token_sha256=None, created_at=now()))
            conn.execute(m.principal_grant.insert().values(
                principal_id=pid, company_id=cid, permission="view"))
        else:
            administration.add_principal(conn, "Bo", ["view"], [cid])
            administration.grant(conn, "Bo", ["view"], cid)
    return door.person(engine), door.person(engine, "Bo")


def _mint(engine, name="owner"):
    with engine.begin() as conn:
        return administration.mint_sign_in_code(conn, name, "owner")


def _export(engine, owner):
    read = door.act(engine, "export_books", {}, owner)
    assert read["kind"] == "read", read
    name = read["data"]["path"]
    assert name.endswith(".zip") and "/" not in name
    return name


async def _call(app, method, path, body=None, cookies=None, headers=None):
    messages: list = []
    if body is None:
        raw = b""
    elif isinstance(body, dict):
        raw = json.dumps(body).encode()
    elif isinstance(body, bytes):
        raw = body
    else:
        raw = str(body).encode()
    hdrs = [(b"content-type", b"application/json"),
            (b"content-length", str(len(raw)).encode())]
    if cookies:
        cookie_str = "; ".join(f"{k}={v}" for k, v in cookies.items() if v is not None)
        if cookie_str:
            hdrs.append((b"cookie", cookie_str.encode()))
    if headers:
        for key, value in headers.items():
            hdrs.append((key.lower().encode(), str(value).encode()))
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
    resp_headers = []
    for item in messages:
        if item["type"] == "http.response.start":
            resp_headers = item.get("headers", [])
    payload = b"".join(item.get("body", b"") for item in messages
                       if item["type"] == "http.response.body")
    hdr_dict: dict[str, str] = {}
    set_cookies: list[str] = []
    for key, value in resp_headers:
        name = key.decode().lower()
        text = value.decode()
        if name == "set-cookie":
            set_cookies.append(text)
        else:
            hdr_dict[name] = text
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
    status, _, set_cookies, payload = await _call(
        app, "POST", "/api/sign-in", {"name": name, "code": code})
    assert status == 200, payload.decode()
    cookies = _cookies(set_cookies)
    assert "erpclaw_session" in cookies and "erpclaw_csrf" in cookies
    return cookies, code


def test_1_exports_page_lists_newest_first_with_size(engine):
    async def scenario():
        owner, _ = _make_bo(engine)
        built = build_open(engine, owner, open_page=False)
        cookies, _ = await _sign_in(built.app, engine, "owner")
        status, hdrs, _, payload = await _call(built.app, "GET", "/exports", None, cookies)
        assert status == 200
        assert "text/html" in hdrs["content-type"]
        html = payload.decode()
        assert "Your exports" in html
        assert "No exports yet." in html
        first = _export(engine, owner)
        second = _export(engine, owner)
        assert first != second
        folder = db.data_root() / "exports"
        # The sort key is the modified time, not the creation order.
        os.utime(folder / first, (1700000200, 1700000200))
        os.utime(folder / second, (1700000100, 1700000100))
        first_size = (folder / first).stat().st_size
        second_size = (folder / second).stat().st_size
        status, _, _, payload = await _call(built.app, "GET", "/exports", None, cookies)
        assert status == 200
        html = payload.decode()
        assert "Your exports" in html
        assert "No exports yet." not in html
        assert f"/exports/{first}" in html and f"/exports/{second}" in html
        assert str(first_size) in html and str(second_size) in html
        assert html.index(first) < html.index(second)
        day = datetime.fromtimestamp(1700000200, tz=timezone.utc).date().isoformat()
        assert day in html
        assert "<style>" in html

    asyncio.run(scenario())


def test_2_download_returns_exact_bytes_or_404(engine):
    async def scenario():
        owner, _ = _make_bo(engine)
        built = build_open(engine, owner, open_page=False)
        cookies, _ = await _sign_in(built.app, engine, "owner")
        name = _export(engine, owner)
        wanted = (db.data_root() / "exports" / name).read_bytes()
        assert len(wanted) > 0
        status, hdrs, _, payload = await _call(
            built.app, "GET", f"/exports/{name}", None, cookies)
        assert status == 200
        assert hdrs["content-type"].startswith("application/zip")
        assert hdrs["content-disposition"] == f'attachment; filename="{name}"'
        assert payload == wanted
        for bad in ("/exports/../page.py", "/exports/no-such-file.zip",
                    "/exports/report.txt", "/exports/..\\page.py"):
            status, _, _, payload = await _call(built.app, "GET", bad, None, cookies)
            assert status == 404, bad
            assert payload == b"Not found", bad

    asyncio.run(scenario())


def test_3_signed_out_redirects_and_401s(engine):
    async def scenario():
        owner, _ = _make_bo(engine)
        built = build_open(engine, owner, open_page=False)
        name = _export(engine, owner)
        status, hdrs, _, _ = await _call(built.app, "GET", "/exports", None, None)
        assert status == 302
        assert hdrs.get("location") == "/sign-in"
        status, _, _, payload = await _call(
            built.app, "GET", f"/exports/{name}", None, None)
        assert status == 401
        assert json.loads(payload.decode()) == {"error": "sign_in_needed"}

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_4_bo_without_export_right_gets_403(engine):
    async def scenario():
        owner, _ = _make_bo(engine)
        built = build_open(engine, owner, open_page=False)
        name = _export(engine, owner)
        wanted = (db.data_root() / "exports" / name).read_bytes()
        cookies, _ = await _sign_in(built.app, engine, "Bo")
        status, _, _, payload = await _call(built.app, "GET", "/exports", None, cookies)
        assert status == 403
        assert json.loads(payload.decode()) == {"error": "forbidden"}
        status, _, _, payload = await _call(
            built.app, "GET", f"/exports/{name}", None, cookies)
        assert status == 403
        assert json.loads(payload.decode()) == {"error": "forbidden"}
        assert wanted not in payload and name not in payload.decode()

    asyncio.run(scenario())


def test_5_open_mode_needs_the_token(engine):
    async def scenario():
        from erpclaw_books_server.page import OPEN_TOKEN_NEEDED

        owner, _ = _make_bo(engine)
        assert door.books_marked(engine)
        built = build_open(engine, owner, open_page=True)
        name = _export(engine, owner)
        status, _, _, payload = await _call(built.app, "GET", "/exports", None, None)
        assert status == 403
        assert json.loads(payload.decode()) == {"error": OPEN_TOKEN_NEEDED}
        status, _, _, payload = await _call(
            built.app, "GET", f"/exports/{name}", None, None)
        assert status == 403
        assert json.loads(payload.decode()) == {"error": OPEN_TOKEN_NEEDED}

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_6_no_secret_leaks_in_pages_or_payloads(engine):
    async def scenario():
        owner, _ = _make_bo(engine)
        built = build_open(engine, owner, open_page=False)
        name = _export(engine, owner)
        card = door.act(engine, "create_invoice", dict(INVOICE), owner)
        assert card["kind"] == "card", card
        card_id, digest = card["card_id"], card["digest"]
        with engine.begin() as conn:
            token = administration.issue_token(conn, "owner")
        code = _mint(engine, "owner")
        status, _, set_cookies, payload = await _call(
            built.app, "POST", "/api/sign-in", {"name": "owner", "code": code})
        assert status == 200
        sign_in_body = payload.decode()
        secret = _cookies(set_cookies)["erpclaw_session"]
        cookies = _cookies(set_cookies)
        outputs = [sign_in_body]
        status, _, _, payload = await _call(built.app, "GET", "/exports", None, cookies)
        assert status == 200
        outputs.append(payload.decode())
        status, _, _, payload = await _call(
            built.app, "GET", f"/exports/{name}", None, cookies)
        assert status == 200
        zip_bytes = payload
        status, _, _, payload = await _call(
            built.app, "GET", "/exports/no-such-file.zip", None, cookies)
        assert status == 404
        outputs.append(payload.decode())
        status, _, _, payload = await _call(built.app, "GET", "/exports", None, None)
        assert status == 302
        outputs.append(payload.decode())
        status, _, _, payload = await _call(
            built.app, "GET", f"/exports/{name}", None, None)
        assert status == 401
        outputs.append(payload.decode())
        bo_cookies, _ = await _sign_in(built.app, engine, "Bo")
        status, _, _, payload = await _call(built.app, "GET", "/exports", None, bo_cookies)
        assert status == 403
        outputs.append(payload.decode())
        for blob in outputs:
            assert "card_id" not in blob
            assert "digest" not in blob
            assert card_id not in blob
            assert digest not in blob
            assert secret not in blob
            assert code not in blob
            assert token not in blob
        assert card_id.encode() not in zip_bytes
        assert digest.encode() not in zip_bytes
        assert secret.encode() not in zip_bytes
        assert code.encode() not in zip_bytes
        assert token.encode() not in zip_bytes

    asyncio.run(scenario())
