"""POST /upload holds a file for 24 hours.

Only a signed-in person with the draft right may upload; a file over 10 MB is refused before its whole body is
read; the answer carries the upload id."""
from __future__ import annotations

import asyncio
import json
from urllib.parse import quote

from sqlalchemy import select

from erpclaw_books_server.app import build_app
from erpclaw_books_server.settings import Settings
from erpclaw_core import administration, door, files
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx

from file_samples import HTML, JPG_EXIF, PDF, PDF_JS, PNG
from conftest import IS_SQLITE_RUN
import pytest

BIG = b"%" * (files.MAX_SIZE + 1)
EXACT = PDF + b"% pad\n" * ((files.MAX_SIZE - len(PDF)) // 6 + 1)
EXACT = EXACT[:files.MAX_SIZE]
assert len(EXACT) == files.MAX_SIZE and EXACT.startswith(b"%PDF-")


def _settings(**overrides):
    values = {"listen": "127.0.0.1:8001", "host": "127.0.0.1", "port": 8001,
              "public_url": "http://127.0.0.1:8001", "tools": None,
              "link_request": "auto", "open_page": False}
    values.update(overrides)
    return Settings(**values)


async def _call(app, method, path, body=b"", *, cookies=None, headers=None, query=b"", length=True, chunk=1 << 20):
    """One ASGI call with a counting body: returns status, payload bytes and how much of the body was pulled."""
    messages: list = []
    pulled = {"calls": 0, "bytes": 0}
    pending = [body[i:i + chunk] for i in range(0, len(body), chunk)] or [b""]
    hdrs = [(b"content-type", b"application/octet-stream")]
    if length:
        hdrs.append((b"content-length", str(len(body)).encode()))
    if cookies:
        joined = "; ".join(f"{k}={v}" for k, v in cookies.items())
        hdrs.append((b"cookie", joined.encode()))
    for key, value in (headers or {}).items():
        hdrs.append((key.lower().encode(), str(value).encode()))
    scope = {"type": "http", "http_version": "1.1", "method": method, "scheme": "http",
             "path": path, "raw_path": path.encode(), "query_string": query,
             "headers": hdrs, "client": ("testclient", 50000), "server": ("testserver", 80)}

    async def receive():
        pulled["calls"] += 1
        if pending:
            part = pending.pop(0)
            pulled["bytes"] += len(part)
            return {"type": "http.request", "body": part, "more_body": bool(pending)}
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        messages.append(message)

    await app(scope, receive, send)
    status = next(item["status"] for item in messages if item["type"] == "http.response.start")
    payload = b"".join(item.get("body", b"") for item in messages if item["type"] == "http.response.body")
    return status, payload, pulled


async def _sign_in(app, engine, name):
    with engine.begin() as conn:
        code = administration.mint_sign_in_code(conn, name, "owner")
    scope_messages: list = []
    raw = json.dumps({"name": name, "code": code}).encode()
    scope = {"type": "http", "http_version": "1.1", "method": "POST", "scheme": "http",
             "path": "/api/sign-in", "raw_path": b"/api/sign-in", "query_string": b"",
             "headers": [(b"content-type", b"application/json"),
                         (b"content-length", str(len(raw)).encode())],
             "client": ("testclient", 50000), "server": ("testserver", 80)}

    async def receive():
        nonlocal raw
        part, raw = raw, b""
        return {"type": "http.request", "body": part, "more_body": False}

    async def send(message):
        scope_messages.append(message)

    await app(scope, receive, send)
    status = next(item["status"] for item in scope_messages if item["type"] == "http.response.start")
    assert status == 200
    cookies = {}
    for item in scope_messages:
        for key, value in item.get("headers", []):
            if key == b"set-cookie":
                first = value.decode().split(";", 1)[0].strip()
                if "=" in first:
                    name, _, value = first.partition("=")
                    cookies[name] = value.strip('"')
    assert "erpclaw_session" in cookies and "erpclaw_csrf" in cookies
    return cookies


def _persons(engine):
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        if IS_SQLITE_RUN:  # file books refuse a second person at creation; seed the rows as setup
            from erpclaw_core.common import new_id, now

            for name, perms in (("clerk", ["view", "draft"]), ("Bo", ["view"])):
                pid = new_id()
                conn.execute(m.principal.insert().values(
                    id=pid, name=name, kind="person", disabled=False, grants_version=1,
                    token_sha256=None, created_at=now()))
                for perm in perms:
                    conn.execute(m.principal_grant.insert().values(
                        principal_id=pid, company_id=cid, permission=perm))
        else:
            administration.add_principal(conn, "clerk", ["view", "draft"], [cid])
            administration.add_principal(conn, "Bo", ["view"], [cid])


def _upload(engine, app, cookies, body, name, **kw):
    headers = {"x-csrf": cookies["erpclaw_csrf"]}
    query = f"name={quote(name)}".encode()
    return asyncio.run(_call(app, "POST", "/upload", body, cookies=cookies, headers=headers, query=query, **kw))


@pytest.mark.postgres_only("roles and grants")
def test_a_signed_in_person_with_the_draft_right_may_upload(engine):
    _persons(engine)
    built = build_app(engine, settings=_settings())
    for who in ("owner", "clerk"):
        cookies = asyncio.run(_sign_in(built.app, engine, who))
        status, payload, _ = _upload(engine, built.app, cookies, PDF, "contract.pdf")
        assert status == 200, payload.decode()
        answered = json.loads(payload.decode())
        assert (answered["name"], answered["media_type"], answered["size"]) == (
            "contract.pdf", "application/pdf", len(PDF))
        assert answered["upload_id"] and answered["expires_at"]
    with engine.connect() as conn:
        rows = conn.execute(select(m.upload.c.person, m.upload.c.name)).all()
    assert sorted(rows) == [("clerk", "contract.pdf"), ("owner", "contract.pdf")]


@pytest.mark.postgres_only("roles and grants")
def test_only_a_signed_in_person_with_the_write_right_may_upload(engine):
    _persons(engine)
    built = build_app(engine, settings=_settings())
    status, payload, _ = asyncio.run(_call(built.app, "POST", "/upload", PDF, query=b"name=a.pdf"))
    assert status == 401 and json.loads(payload.decode()) == {"error": "sign_in_needed"}
    cookies = asyncio.run(_sign_in(built.app, engine, "Bo"))
    status, payload, _ = _upload(engine, built.app, cookies, PDF, "a.pdf")
    assert status == 403 and json.loads(payload.decode()) == {"error": "forbidden"}
    cookies = asyncio.run(_sign_in(built.app, engine, "owner"))
    bad = dict(cookies, erpclaw_csrf="wrong")
    status, payload, _ = asyncio.run(_call(
        built.app, "POST", "/upload", PDF, cookies=cookies,
        headers={"x-csrf": "wrong"}, query=b"name=a.pdf"))
    assert status == 403 and json.loads(payload.decode()) == {"error": "forged_request"}
    assert bad  # the tampered cookie jar was built, the header carried the wrong token


def test_an_upload_over_10_mb_is_refused_before_its_body_is_read(engine):
    _persons(engine)
    built = build_app(engine, settings=_settings())
    cookies = asyncio.run(_sign_in(built.app, engine, "owner"))
    status, payload, pulled = _upload(engine, built.app, cookies, BIG, "big.pdf")
    assert status == 400 and json.loads(payload.decode()) == {"error": "file_size_refused"}
    assert pulled["calls"] == 0  # the Content-Length gave it away: not one byte was pulled


def test_without_a_length_the_stream_stops_past_10_mb(engine):
    _persons(engine)
    built = build_app(engine, settings=_settings())
    body = b"%" * (files.MAX_SIZE + 5 * (1 << 20))
    cookies = asyncio.run(_sign_in(built.app, engine, "owner"))
    status, payload, pulled = _upload(engine, built.app, cookies, body, "big.pdf", length=False)
    assert status == 400 and json.loads(payload.decode()) == {"error": "file_size_refused"}
    assert pulled["bytes"] <= files.MAX_SIZE + (1 << 20) < len(body)


def test_a_file_of_exactly_10_mb_is_held(engine):
    _persons(engine)
    built = build_app(engine, settings=_settings())
    cookies = asyncio.run(_sign_in(built.app, engine, "owner"))
    status, payload, _ = _upload(engine, built.app, cookies, EXACT, "full.pdf")
    assert status == 200, payload.decode()[:200]
    assert json.loads(payload.decode())["size"] == files.MAX_SIZE


def test_the_route_checks_names_types_and_content(engine):
    _persons(engine)
    built = build_app(engine, settings=_settings())
    cookies = asyncio.run(_sign_in(built.app, engine, "owner"))
    cases = [("a/b.pdf", PDF, "attachment_name"), ("", PDF, "attachment_name"),
             ("a.pdf", HTML, "file_type_refused"), ("x.pdf", PDF_JS, "pdf_active_content"),
             ("empty.pdf", b"", "file_empty")]
    for name, body, code in cases:
        status, payload, _ = _upload(engine, built.app, cookies, body, name)
        assert status == 400 and json.loads(payload.decode()) == {"error": code}, (name, code)
    status, payload, _ = _upload(engine, built.app, cookies, PNG, "photo.pdf")
    assert status == 200
    assert json.loads(payload.decode())["media_type"] == "image/png"
    status, payload, _ = _upload(engine, built.app, cookies, JPG_EXIF, "site.jpg")
    assert status == 200 and json.loads(payload.decode())["size"] < len(JPG_EXIF)
    with engine.connect() as conn:
        from erpclaw_core import uploads

        uid = json.loads(payload.decode())["upload_id"]
        _, data = uploads.read(company_ctx(conn), uid)
    assert b"GPS-SECRET" not in data


def test_in_the_open_mode_the_owner_may_upload_without_signing_in(engine):
    token = "3" * 43
    built = build_app(engine, settings=_settings(open_page=True, open_token=token),
                      person_resolver=lambda ctx: door.person(engine))
    status, payload, _ = asyncio.run(_call(built.app, "POST", "/upload", PDF, query=b"name=a.pdf",
                                            cookies={"erpclaw_open": token}))
    assert status == 200, payload.decode()[:200]
    assert json.loads(payload.decode())["name"] == "a.pdf"
