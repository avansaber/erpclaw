"""Connect the new parts to the server."""
from __future__ import annotations

import asyncio
import copy
import json
import re

from mcp import Client
from sqlalchemy import select

from erpclaw_books_server.cards import utcnow
from erpclaw_core import administration, door
from erpclaw_core import models as m
from conftest import IS_SQLITE_RUN
from test_books_server_helpers import (
    build_open,
    changed,
    latest_approval,
    meta,
    picture,
    pictures,
    tool_payload,
)
import pytest

INVOICE = {"customer": "Acme Corporation", "items": [{"item": "Copper Wire", "quantity": "2"}]}
ANA_RIGHTS = ("view", "draft", "approve", "post", "reverse", "close_period", "export")
BO_RIGHTS = ("view",)
PRIYA_RIGHTS = ("view", "draft")


def _make_persons(engine):
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        if IS_SQLITE_RUN:  # file books refuse a second person at creation; seed the rows as setup
            from erpclaw_core.common import new_id, now

            for name, rights in (("Ana", ANA_RIGHTS), ("Bo", BO_RIGHTS), ("Priya", PRIYA_RIGHTS)):
                pid = new_id()
                conn.execute(m.principal.insert().values(
                    id=pid, name=name, kind="person", disabled=False, grants_version=1,
                    token_sha256=None, created_at=now()))
                for perm in rights:
                    conn.execute(m.principal_grant.insert().values(
                        principal_id=pid, company_id=cid, permission=perm))
        else:
            administration.add_principal(conn, "Ana", ["view"], [cid])
            administration.grant(conn, "Ana", list(ANA_RIGHTS), cid)
            administration.add_principal(conn, "Bo", ["view"], [cid])
            administration.grant(conn, "Bo", list(BO_RIGHTS), cid)
            administration.add_principal(conn, "Priya", ["view"], [cid])
            administration.grant(conn, "Priya", list(PRIYA_RIGHTS), cid)
    return {
        "owner": door.person(engine),
        "Ana": door.person(engine, "Ana"),
        "Bo": door.person(engine, "Bo"),
        "Priya": door.person(engine, "Priya"),
    }


def _mint(engine, name="Ana"):
    with engine.begin() as conn:
        return administration.mint_sign_in_code(conn, name, "owner")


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


@pytest.mark.postgres_only("roles and grants")
def test_1_sign_in_sets_cookies_and_me(engine):
    async def scenario():
        _make_persons(engine)
        owner = door.person(engine)
        built = build_open(engine, owner, open_page=False)
        code = _mint(engine, "Ana")
        status, _, set_cookies, payload = await _call(
            built.app, "POST", "/api/sign-in", {"name": "Ana", "code": code})
        assert status == 200
        assert json.loads(payload.decode()) == {"name": "Ana"}
        assert len(set_cookies) == 2
        cookies = _cookies(set_cookies)
        assert re.fullmatch(r"[A-Za-z0-9_-]{43}", cookies["erpclaw_session"])
        assert re.fullmatch(r"[A-Za-z0-9_-]{43}", cookies["erpclaw_csrf"])
        sess_line = next(line for line in set_cookies if line.startswith("erpclaw_session="))
        csrf_line = next(line for line in set_cookies if line.startswith("erpclaw_csrf="))
        assert "HttpOnly" in sess_line
        assert "samesite=lax" in sess_line.lower()
        assert "Path=/" in sess_line
        assert "Secure" not in sess_line
        assert "HttpOnly" not in csrf_line
        assert "samesite=lax" in csrf_line.lower()
        assert "Path=/" in csrf_line
        status, _, _, payload = await _call(built.app, "GET", "/api/me", None, cookies)
        assert status == 200
        assert json.loads(payload.decode()) == {"name": "Ana"}
        status, _, set_cookies_bad, payload = await _call(
            built.app, "POST", "/api/sign-in", {"name": "Ana", "code": "not-a-real-code"})
        assert status == 401
        assert json.loads(payload.decode()) == {"error": "invalid_sign_in"}
        assert set_cookies_bad == []
        blob = payload.decode()
        assert code not in blob and cookies["erpclaw_session"] not in blob

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_2_invoice_card_needs_sign_in_and_csrf(engine):
    async def scenario():
        persons = _make_persons(engine)
        built = build_open(engine, persons["Ana"], open_page=False)
        async with Client(built.mcp_server, mode="legacy") as client:
            result = await client.call_tool("create_invoice", dict(INVOICE), meta=meta("s-w1c4-2"))
            out = tool_payload(result)
            assert out["kind"] == "card_waits" and "link" in out
            assert out["waits_for"] == "you"
            link = out["link"]
            assert link.startswith("http://127.0.0.1:8001/a/")
            token = link.rsplit("/a/", 1)[1]
            assert re.fullmatch(r"[A-Za-z0-9_-]{43}", token)
            blob = json.dumps(out)
            assert "card_id" not in blob and "digest" not in blob
            with pictures() as pic:
                card_id, digest = latest_approval(pic)
                assert card_id not in blob and digest not in blob
        status, hdrs, _, _ = await _call(built.app, "GET", f"/a/{token}", None, None)
        assert status == 302
        assert hdrs.get("location") == "/sign-in"
        cookies, code = await _sign_in(built.app, engine, "Ana")
        csrf = cookies["erpclaw_csrf"]
        status, _, _, payload = await _call(built.app, "GET", f"/a/{token}", None, cookies)
        assert status == 200
        html = payload.decode()
        assert "Yes, go ahead" in html
        assert "card_id" not in html and "digest" not in html
        assert card_id not in html and digest not in html
        status, _, _, payload = await _call(built.app, "GET", f"/api/cards/{token}", None, cookies)
        assert status == 200
        assert json.loads(payload.decode())["state"] == "waits"
        status, _, _, payload = await _call(
            built.app, "POST", f"/api/cards/{token}/yes",
            {"version": built.store.by_token(token, utcnow()).version}, cookies)
        assert status == 403
        assert json.loads(payload.decode()) == {"error": "forged_request"}
        status, _, _, payload = await _call(built.app, "GET", f"/api/cards/{token}", None, cookies)
        assert json.loads(payload.decode())["state"] == "waits"
        status, _, _, payload = await _call(
            built.app, "POST", f"/api/cards/{token}/yes",
            {"csrf": csrf, "version": built.store.by_token(token, utcnow()).version}, cookies)
        assert status == 200
        answered = json.loads(payload.decode())
        assert answered["state"] == "posted"
        assert answered["data"]["total"] == "56.00"
        assert answered["data"]["number"].startswith("INV-2026-")
        blob = json.dumps(answered)
        assert "card_id" not in blob and "digest" not in blob
        assert card_id not in blob and digest not in blob
        for text in (html, blob, json.dumps(out)):
            assert cookies["erpclaw_session"] not in text
            assert code not in text

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_3_bo_cannot_approve_ana_card(engine):
    async def scenario():
        from erpclaw_books_server.cards import utcnow

        persons = _make_persons(engine)
        built = build_open(engine, persons["Ana"], open_page=False)
        async with Client(built.mcp_server, mode="legacy") as client:
            result = await client.call_tool("create_invoice", dict(INVOICE), meta=meta("s-w1c4-3"))
            out = tool_payload(result)
            token = out["link"].rsplit("/a/", 1)[1]
        cookies_bo, code_bo = await _sign_in(built.app, engine, "Bo")
        csrf_bo = cookies_bo["erpclaw_csrf"]
        status, _, _, payload = await _call(built.app, "GET", f"/a/{token}", None, cookies_bo)
        assert status == 200
        html = payload.decode()
        assert "Yes, go ahead" not in html
        assert "You can prepare this, but another person must approve it." in html
        status, _, _, payload = await _call(built.app, "GET", f"/api/cards/{token}", None, cookies_bo)
        assert status == 200
        assert json.loads(payload.decode())["approvable"] is False
        with pictures() as pic:
            before = picture(pic)
            status, _, _, payload = await _call(
                built.app, "POST", f"/api/cards/{token}/yes",
                {"csrf": csrf_bo, "version": built.store.by_token(token, utcnow()).version}, cookies_bo)
            assert status == 200
            answered = json.loads(payload.decode())
            assert answered["state"] == "refused"
            card = built.store.by_token(token, utcnow())
            assert card is not None and card.outcome is not None
            assert card.outcome.get("code") == "forbidden"
            assert card.outcome.get("kind") == "refusal"
            after = picture(pic)
            assert "ledger_entry" not in changed(before, after)
        status, _, _, payload = await _call(built.app, "GET", "/api/waiting", None, cookies_bo)
        assert status == 200
        assert json.loads(payload.decode())["others"] == []
        for text in (html, json.dumps(answered), json.dumps(out)):
            assert "card_id" not in text and "digest" not in text
            assert cookies_bo["erpclaw_session"] not in text
            assert code_bo not in text

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_4_waiting_mine_and_others(engine):
    async def scenario():
        persons = _make_persons(engine)
        built = build_open(engine, persons["Ana"], open_page=False)
        async with Client(built.mcp_server, mode="legacy") as client:
            result = await client.call_tool("create_invoice", dict(INVOICE), meta=meta("s-w1c4-4-ana"))
            out_ana = tool_payload(result)
            assert out_ana["kind"] == "card_waits" and "link" in out_ana
        owner_card = door.act(engine, "create_invoice", dict(INVOICE), persons["owner"])
        assert owner_card["kind"] == "card"
        cookies, code = await _sign_in(built.app, engine, "Ana")
        status, _, _, payload = await _call(built.app, "GET", "/api/waiting", None, cookies)
        assert status == 200
        data = json.loads(payload.decode())
        assert len(data["mine"]) == 1 and len(data["others"]) == 1
        assert data["mine"][0]["link"].startswith("/a/")
        assert data["others"][0]["link"].startswith("/a/")
        assert data["mine"][0]["prepared_by"] == "Ana"
        assert data["others"][0]["prepared_by"] == "owner"
        blob = json.dumps(data)
        assert "card_id" not in blob and "digest" not in blob
        status, _, _, payload = await _call(built.app, "GET", "/waiting", None, cookies)
        assert status == 200
        html = payload.decode()
        assert "Waiting for your OK" in html
        assert "Create and submit" in html or "invoice" in html.lower()
        assert html.count("Yes, go ahead") == 2
        for text in (blob, html, json.dumps(out_ana)):
            assert cookies["erpclaw_session"] not in text
            assert code not in text

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_5_sign_out_clears_and_me_401(engine):
    async def scenario():
        _make_persons(engine)
        owner = door.person(engine)
        built = build_open(engine, owner, open_page=False)
        cookies, _code = await _sign_in(built.app, engine, "Ana")
        csrf = cookies["erpclaw_csrf"]
        status, _, _, payload = await _call(built.app, "GET", "/api/me", None, cookies)
        assert status == 200
        status, _, set_cookies_out, payload = await _call(
            built.app, "POST", "/api/sign-out", {"csrf": csrf}, cookies)
        assert status == 200
        assert json.loads(payload.decode()) == {"ok": True}
        assert len(set_cookies_out) >= 2
        for name in ("erpclaw_session", "erpclaw_csrf"):
            line = next((item for item in set_cookies_out if item.startswith(name + "=")), None)
            assert line is not None, name
            low = line.lower()
            assert "max-age=0" in low or line.split(";", 1)[0].strip().endswith("=")
        status, _, _, payload = await _call(built.app, "GET", "/api/me", None, cookies)
        assert status == 401
        assert json.loads(payload.decode()) == {"error": "sign_in_needed"}
        status, _, _, payload = await _call(built.app, "GET", "/api/me", None, None)
        assert status == 401

    asyncio.run(scenario())


def _w1a2_row(i: int) -> dict:
    return {"name": f"Customer {i:03d}", "value": f"{1000 + i}.00"}


def _w1a2_pad_text(result: dict, target: int) -> dict:
    size = len(json.dumps(result, sort_keys=True).encode("utf-8"))
    pad = target - size
    assert pad > 8, pad
    result["text"] += "\n" + "pad:" + "x" * (pad - 6)
    assert len(json.dumps(result, sort_keys=True).encode("utf-8")) == target
    return result


def _w1a2_big_read() -> dict:
    rows = [_w1a2_row(i) for i in range(400)]
    lines = ["Owed to us as of 26 Oct 2026:"] + [
        f"{row['name']}: {row['value']} USD" for row in rows]
    amounts = [{"what": "row", "of": row["name"], "value": row["value"], "currency": "USD"}
               for row in rows[::10]]
    amounts.append({"what": "total", "of": None, "value": "99999999.99", "currency": "USD"})
    return _w1a2_pad_text(
        {"kind": "read", "action": "get_metric", "fields": {"metric": "receivables"},
         "text": "\n".join(lines), "data": {"metric": "receivables", "rows": rows},
         "amounts": amounts, "source": None},
        61220)


def test_6_cut_runs_on_wire(engine, monkeypatch):
    big = _w1a2_big_read()
    assert len(json.dumps(big, sort_keys=True).encode("utf-8")) == 61220
    monkeypatch.setattr(door, "act", lambda *args, **kwargs: copy.deepcopy(big))

    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner, open_page=False)
        async with Client(built.mcp_server, mode="legacy") as client:
            result = await client.call_tool(
                "get_metric", {"metric": "receivables"}, meta=meta("s-w1c4-6"))
            out = tool_payload(result)
            assert out["kind"] == "read"
            size = len(json.dumps(out, sort_keys=True).encode("utf-8"))
            assert size <= 50000
            last = out["text"].splitlines()[-1]
            assert last.startswith("(The result was cut: showing ")
            assert last.endswith(" of 400 rows. Narrow the request.)")
            assert out["data"]["cut"]["total"] == 400
            assert out["data"]["cut"]["kept"] < 400

    asyncio.run(scenario())


def test_7_open_mode_still_works(engine):
    async def scenario():
        from erpclaw_books_server.settings import OPEN_TOKEN_COOKIE

        owner = door.person(engine)
        assert door.books_marked(engine)
        built_open = build_open(engine, owner, open_page=True)
        cookies = {OPEN_TOKEN_COOKIE: built_open.settings.open_token}
        async with Client(built_open.mcp_server, mode="legacy") as client:
            result = await client.call_tool("create_invoice", dict(INVOICE), meta=meta("s-w1c4-7-open"))
            out = tool_payload(result)
            token = out["link"].rsplit("/a/", 1)[1]
        status, _, _, payload = await _call(built_open.app, "GET", f"/a/{token}", None, cookies)
        assert status == 200
        assert "Yes, go ahead" in payload.decode()
        status, _, _, payload = await _call(
            built_open.app, "POST", f"/api/cards/{token}/yes",
            {"version": built_open.store.by_token(token, utcnow()).version}, cookies)
        assert status == 200
        assert json.loads(payload.decode())["state"] == "posted"
        built_closed = build_open(engine, owner, open_page=False)
        status, _, _, payload = await _call(
            built_closed.app, "POST", f"/api/cards/{token}/yes",
            {"version": built_open.store.by_token(token, utcnow()).version}, None)
        assert status == 401
        assert json.loads(payload.decode()) == {"error": "sign_in_needed"}
        status, _, _, payload = await _call(
            built_closed.app, "GET", f"/api/cards/{token}", None, None)
        assert status == 401
        status, hdrs, _, _ = await _call(built_closed.app, "GET", f"/a/{token}", None, None)
        assert status == 302 and hdrs.get("location") == "/sign-in"

    asyncio.run(scenario())


def test_8_waiting_mints_link_for_unstored_card(engine):
    async def scenario():
        persons = _make_persons(engine)
        built = build_open(engine, persons["owner"], open_page=False)
        assert len(built.store) == 0
        card_res = door.act(engine, "create_invoice", dict(INVOICE), persons["Ana"])
        assert card_res["kind"] == "card"
        cookies, code = await _sign_in(built.app, engine, "owner")
        csrf = cookies["erpclaw_csrf"]
        status, _, _, payload = await _call(built.app, "GET", "/api/waiting", None, cookies)
        assert status == 200
        data = json.loads(payload.decode())
        assert len(data["mine"]) == 0
        assert len(data["others"]) == 1
        other = data["others"][0]
        link = other["link"]
        assert link.startswith("/a/")
        token = link[len("/a/"):]
        assert re.fullmatch(r"[A-Za-z0-9_-]{43}", token)
        assert other["prepared_by"] == "Ana"
        status, _, _, payload = await _call(built.app, "GET", link, None, cookies)
        assert status == 200
        assert "Yes, go ahead" in payload.decode()
        status, _, _, payload = await _call(
            built.app, "POST", f"/api/cards/{token}/yes",
            {"csrf": csrf, "version": other["version"]}, cookies)
        assert status == 200
        answered = json.loads(payload.decode())
        assert answered["state"] == "posted"
        assert answered["prepared_by"] == "Ana"
        assert answered["approved_by"] == "owner"
        assert answered["data"]["total"] == "56.00"
        for text in (json.dumps(data), json.dumps(answered)):
            assert "card_id" not in text and "digest" not in text
            assert cookies["erpclaw_session"] not in text
            assert code not in text

    asyncio.run(scenario())


def test_9_priya_invoice_via_waiting_page(engine):
    async def scenario():
        persons = _make_persons(engine)
        built = build_open(engine, persons["owner"], open_page=False)
        fields = {"customer": "Initech",
                  "items": [{"item": "Motor Housing Unit", "quantity": "3", "rate": "120.00"}]}
        card_res = door.act(engine, "create_invoice", fields, persons["Priya"])
        assert card_res["kind"] == "card"
        assert card_res["approvable"] is False
        cookies, code = await _sign_in(built.app, engine, "owner")
        csrf = cookies["erpclaw_csrf"]
        status, _, _, payload = await _call(built.app, "GET", "/api/waiting", None, cookies)
        assert status == 200
        data = json.loads(payload.decode())
        assert len(data["others"]) == 1
        link = data["others"][0]["link"]
        assert link.startswith("/a/")
        token = link[len("/a/"):]
        status, _, _, payload = await _call(
            built.app, "POST", f"/api/cards/{token}/yes",
            {"csrf": csrf, "version": data["others"][0]["version"]}, cookies)
        assert status == 200
        answered = json.loads(payload.decode())
        assert answered["state"] == "posted"
        assert answered["data"]["total"] == "360.00"
        assert answered["data"]["number"].startswith("INV-2026-")
        assert answered["prepared_by"] == "Priya"
        assert answered["approved_by"] == "owner"
        lines = [line for posting in answered["ledger"] for line in posting["lines"]]
        hit_1200 = [line for line in lines if line["account"] == "1200"]
        hit_4100 = [line for line in lines if line["account"] == "4100"]
        assert hit_1200 and hit_1200[0]["side"] == "debit"
        assert hit_1200[0]["amount"] == "360.00" and hit_1200[0]["party"] == "Initech"
        assert hit_4100 and hit_4100[0]["side"] == "credit"
        assert hit_4100[0]["amount"] == "360.00"
        for text in (json.dumps(data), json.dumps(answered)):
            assert "card_id" not in text and "digest" not in text
            assert cookies["erpclaw_session"] not in text
            assert code not in text

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_10_no_secret_leaks_on_wire(engine):
    async def scenario():
        persons = _make_persons(engine)
        built = build_open(engine, persons["Ana"], open_page=False)
        code = _mint(engine, "Ana")
        status, _, set_cookies, payload = await _call(
            built.app, "POST", "/api/sign-in", {"name": "Ana", "code": code})
        assert status == 200
        sign_in_body = payload.decode()
        cookies = _cookies(set_cookies)
        secret = cookies["erpclaw_session"]
        csrf = cookies["erpclaw_csrf"]
        async with Client(built.mcp_server, mode="legacy") as client:
            result = await client.call_tool("create_invoice", dict(INVOICE), meta=meta("s-w1c4-10"))
            out = tool_payload(result)
            token = out["link"].rsplit("/a/", 1)[1]
            with pictures() as pic:
                card_id, digest = latest_approval(pic)
        outputs = [sign_in_body, json.dumps(out)]
        status, _, _, payload = await _call(built.app, "GET", "/api/waiting", None, cookies)
        outputs.append(payload.decode())
        status, _, _, payload = await _call(built.app, "GET", "/waiting", None, cookies)
        outputs.append(payload.decode())
        status, _, _, payload = await _call(built.app, "GET", f"/a/{token}", None, cookies)
        outputs.append(payload.decode())
        status, _, _, payload = await _call(built.app, "GET", f"/api/cards/{token}", None, cookies)
        outputs.append(payload.decode())
        status, _, _, payload = await _call(
            built.app, "POST", f"/api/cards/{token}/yes",
            {"csrf": csrf, "version": json.loads(outputs[-1])["version"]}, cookies)
        outputs.append(payload.decode())
        for blob in outputs:
            assert "card_id" not in blob
            assert "digest" not in blob
            assert card_id not in blob
            assert digest not in blob
            assert secret not in blob
            assert code not in blob

    asyncio.run(scenario())


@pytest.mark.postgres_only("more than one person in one books file")
def test_sign_in_cookies_are_secure_on_https(engine):
    """On an https public address both the session and the CSRF cookie carry Secure,
    on sign-in and on sign-out."""
    async def scenario():
        _make_persons(engine)
        owner = door.person(engine)
        built = build_open(engine, owner, open_page=False,
                           settings_kwargs={"public_url": "https://127.0.0.1:8001"})
        code = _mint(engine, "Ana")
        status, _, set_cookies, payload = await _call(
            built.app, "POST", "/api/sign-in", {"name": "Ana", "code": code})
        assert status == 200, payload.decode()
        for name in ("erpclaw_session=", "erpclaw_csrf="):
            line = next(item for item in set_cookies if item.startswith(name))
            assert "Secure" in line, line
        cookies = _cookies(set_cookies)
        status, _, cleared, payload = await _call(
            built.app, "POST", "/api/sign-out", {}, cookies,
            headers={"x-csrf": cookies["erpclaw_csrf"]})
        assert status == 200, payload.decode()
        for name in ("erpclaw_session=", "erpclaw_csrf="):
            line = next(item for item in cleared if item.startswith(name))
            assert "Secure" in line, line

    asyncio.run(scenario())
