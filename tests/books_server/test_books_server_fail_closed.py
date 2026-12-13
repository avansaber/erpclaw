"""The open mode fails closed without a token, and the token is
printed only to a terminal.

A server built in the open mode without a token answers 403 with
``open_token_needed`` on every page route, as a wrong token does; a cookie
does not help when no token is configured. The right token works as before,
and the open mode off answers as before. The start prints the line with the
token only when stdout is a terminal; otherwise it prints the page address
without the token and the path of the token's 0600 file.
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from erpclaw_books_server import cards
from erpclaw_books_server.page import OPEN_TOKEN_NEEDED
from erpclaw_books_server.settings import OPEN_TOKEN_COOKIE, read_open_token
from erpclaw_core import door
from test_books_server_helpers import INVOICE, build_open
from file_samples import PDF

TOKEN = "4" * 43


async def _call(app, method: str, path: str, body=None, *, cookie=None,
                query: bytes = b"") -> tuple[int, list, bytes]:
    """One HTTP request to the web program, with the open-mode cookie only
    when given. Returns the status, the response headers and the payload."""
    if body is None:
        raw = b""
    elif isinstance(body, bytes):
        raw = body
    else:
        raw = json.dumps(body).encode()
    headers = [(b"content-type", b"application/json"),
               (b"content-length", str(len(raw)).encode())]
    if cookie is not None:
        headers.append((b"cookie", f"{OPEN_TOKEN_COOKIE}={cookie}".encode()))
    scope = {"type": "http", "http_version": "1.1", "method": method, "scheme": "http",
             "path": path, "raw_path": path.encode(), "query_string": query,
             "headers": headers, "client": ("testclient", 50000),
             "server": ("testserver", 80)}
    messages: list = []

    async def receive():
        nonlocal raw
        chunk, raw = raw, b""
        return {"type": "http.request", "body": chunk, "more_body": False}

    async def send(message):
        messages.append(message)

    await app(scope, receive, send)
    start = next(item for item in messages if item["type"] == "http.response.start")
    payload = b"".join(item.get("body", b"") for item in messages
                       if item["type"] == "http.response.body")
    return start["status"], list(start.get("headers", [])), payload


def _card_token(engine, built) -> str:
    """The owner prepares an invoice through the door; the server stores its
    card, as the waiting list does. Its page token."""
    card = door.act(engine, "create_invoice", dict(INVOICE), door.person(engine))
    assert card["kind"] == "card"
    return cards.ensure_card(built.store, card, cards.normalize_valid_for(600)).page_token


def _routes(token: str) -> list[tuple[str, str, object]]:
    """Every page route of the web program: method, path and body."""
    return [("GET", "/sign-in", None),
            ("POST", "/api/sign-in", {"name": "owner", "code": "bad-code"}),
            ("POST", "/api/sign-out", {}),
            ("GET", "/api/me", None),
            ("GET", "/waiting", None),
            ("GET", "/api/waiting", None),
            ("GET", f"/a/{token}", None),
            ("GET", f"/api/cards/{token}", None),
            ("GET", f"/api/cards/{token}/photo", None),
            ("POST", f"/api/cards/{token}/yes", {"version": 1}),
            ("POST", f"/api/cards/{token}/no", {"version": 1}),
            ("POST", f"/api/cards/{token}/change", {"note": "make it 3", "version": 1}),
            ("POST", "/api/due-work/prepare", {}),
            ("GET", "/exports", None),
            ("GET", "/exports/no-such-file.zip", None),
            ("GET", "/documents/INV-2026-99999.pdf", None),
            ("POST", "/upload", b"hello")]


def test_open_mode_without_a_token_refuses_every_page_route(engine):
    """Fail closed: open mode, no token configured. Every page route
    answers 403 with ``open_token_needed``; a cookie does not help, and
    nothing is answered."""
    async def scenario():
        built = build_open(engine, door.person(engine), open_token=None)
        assert built.settings.open_token is None
        token = _card_token(engine, built)
        for method, path, body in _routes(token):
            query = b"name=a.txt" if path == "/upload" else b""
            status, _, payload = await _call(built.app, method, path, body, query=query)
            assert status == 403, (method, path, payload)
            assert json.loads(payload) == {"error": OPEN_TOKEN_NEEDED}, (method, path)
        status, _, payload = await _call(
            built.app, "GET", "/api/waiting", cookie="9" * 43)
        assert status == 403
        assert json.loads(payload) == {"error": OPEN_TOKEN_NEEDED}
        assert built.store.by_token(token, cards.utcnow()).state == cards.WAITS

    asyncio.run(scenario())


def test_open_mode_with_a_token_but_no_cookie_refuses_every_page_route(engine):
    """The token is configured but the request carries none: 403 everywhere."""
    async def scenario():
        built = build_open(engine, door.person(engine), open_token=TOKEN)
        token = _card_token(engine, built)
        for method, path, body in _routes(token):
            query = b"name=a.txt" if path == "/upload" else b""
            status, _, payload = await _call(built.app, method, path, body, query=query)
            assert status == 403, (method, path, payload)
            assert json.loads(payload) == {"error": OPEN_TOKEN_NEEDED}, (method, path)
        assert built.store.by_token(token, cards.utcnow()).state == cards.WAITS

    asyncio.run(scenario())


def test_open_mode_with_the_token_answers_every_page_route(engine):
    """The right token in the cookie: every page route answers as before."""
    async def scenario():
        built = build_open(engine, door.person(engine), open_token=TOKEN)
        posted = door.act(engine, "create_invoice", dict(INVOICE), door.person(engine))
        assert posted["kind"] == "card"
        out = door.approve(engine, posted["card_id"], posted["digest"],
                           door.person(engine))
        assert out["kind"] == "posted", out
        number = out["data"]["number"]
        yes_token = _card_token(engine, built)
        no_token = _card_token(engine, built)
        change_token = _card_token(engine, built)

        async def get(path, query=b""):
            status, headers, payload = await _call(built.app, "GET", path, cookie=TOKEN,
                                                   query=query)
            return status, headers, payload

        async def post(path, body, query=b""):
            status, headers, payload = await _call(built.app, "POST", path, body,
                                                   cookie=TOKEN, query=query)
            return status, headers, payload

        status, _, payload = await get("/sign-in")
        assert status == 200 and b"Sign in" in payload
        status, _, payload = await post("/api/sign-in", {"name": "owner", "code": "bad"})
        assert (status, json.loads(payload)) == (401, {"error": "invalid_sign_in"})
        status, _, payload = await post("/api/sign-out", {})
        assert (status, json.loads(payload)) == (200, {"ok": True})
        status, _, payload = await get("/api/me")
        assert (status, json.loads(payload)) == (401, {"error": "sign_in_needed"})
        status, _, payload = await get("/waiting")
        assert status == 200 and b"Waiting for your OK" in payload
        status, _, payload = await get("/api/waiting")
        assert status == 200
        assert set(json.loads(payload)) == {"mine", "others", "done"}
        status, _, payload = await get(f"/a/{yes_token}")
        assert status == 200 and b"Yes, go ahead" in payload
        status, _, payload = await get(f"/api/cards/{yes_token}")
        assert status == 200
        version = json.loads(payload)["version"]
        status, _, payload = await get(f"/api/cards/{yes_token}/photo")
        assert status == 404  # an invoice card shows no photo
        status, _, payload = await post(f"/api/cards/{yes_token}/yes",
                                        {"version": version})
        assert status == 200
        assert json.loads(payload)["state"] == "posted"
        status, _, payload = await get(f"/api/cards/{no_token}")
        version = json.loads(payload)["version"]
        status, _, payload = await post(f"/api/cards/{no_token}/no",
                                        {"version": version})
        assert status == 200
        assert json.loads(payload)["state"] == "declined"
        status, _, payload = await get(f"/api/cards/{change_token}")
        version = json.loads(payload)["version"]
        status, _, payload = await post(f"/api/cards/{change_token}/change",
                                        {"note": "make it 3", "version": version})
        assert status == 200
        answered = json.loads(payload)
        assert answered["state"] == "change_asked" and answered["note"] == "make it 3"
        status, _, payload = await post("/api/due-work/prepare", {})
        assert status == 200
        assert set(json.loads(payload)) == {"prepared", "not_prepared"}
        status, _, payload = await get("/exports")
        assert status == 200 and b"Your exports" in payload
        status, _, payload = await get("/exports/no-such-file.zip")
        assert status == 404
        status, headers, payload = await get(f"/documents/{number}.pdf")
        assert status == 200
        assert any(k == b"content-type" and b"application/pdf" in v
                   for k, v in headers)
        assert payload.startswith(b"%PDF")
        status, _, payload = await post("/upload", PDF, query=b"name=a.pdf")
        assert status == 200
        answered = json.loads(payload)
        assert (answered["name"], answered["media_type"]) == ("a.pdf", "application/pdf")

    asyncio.run(scenario())


def test_open_mode_off_without_a_token_answers_as_before(engine):
    """The open mode off, no token: every page route answers as it did, with
    no token check."""
    async def scenario():
        built = build_open(engine, door.person(engine), open_page=False, open_token=None)
        token = _card_token(engine, built)

        async def get(path, query=b""):
            return await _call(built.app, "GET", path, query=query)

        async def post(path, body, query=b""):
            return await _call(built.app, "POST", path, body, query=query)

        status, _, payload = await get("/sign-in")
        assert status == 200 and b"Sign in" in payload
        status, _, payload = await post("/api/sign-in", {"name": "owner", "code": "bad"})
        assert (status, json.loads(payload)) == (401, {"error": "invalid_sign_in"})
        status, _, payload = await post("/api/sign-out", {})
        assert (status, json.loads(payload)) == (403, {"error": "forged_request"})
        status, _, payload = await get("/api/me")
        assert (status, json.loads(payload)) == (401, {"error": "sign_in_needed"})
        status, headers, _ = await get("/waiting")
        assert status == 302
        assert [v.decode() for k, v in headers if k == b"location"] == ["/sign-in"]
        status, _, payload = await get("/api/waiting")
        assert (status, json.loads(payload)) == (401, {"error": "sign_in_needed"})
        status, headers, _ = await get(f"/a/{token}")
        assert status == 302
        assert [v.decode() for k, v in headers if k == b"location"] == ["/sign-in"]
        status, _, payload = await get(f"/api/cards/{token}")
        assert (status, json.loads(payload)) == (401, {"error": "sign_in_needed"})
        for answer in ("yes", "no", "change"):
            body = {"version": 1} if answer != "change" else {"note": "x", "version": 1}
            status, _, payload = await post(f"/api/cards/{token}/{answer}", body)
            assert (status, json.loads(payload)) == (401, {"error": "sign_in_needed"})
        status, _, payload = await post("/api/due-work/prepare", {})
        assert (status, json.loads(payload)) == (401, {"error": "sign_in_needed"})
        status, headers, _ = await get("/exports")
        assert status == 302
        assert [v.decode() for k, v in headers if k == b"location"] == ["/sign-in"]
        status, _, payload = await get("/exports/no-such-file.zip")
        assert (status, json.loads(payload)) == (401, {"error": "sign_in_needed"})
        status, _, payload = await get("/documents/INV-2026-99999.pdf")
        assert (status, json.loads(payload)) == (401, {"error": "sign_in_needed"})
        status, _, payload = await post("/upload", b"hello", query=b"name=a.txt")
        assert (status, json.loads(payload)) == (401, {"error": "sign_in_needed"})

    asyncio.run(scenario())


def _start_env(monkeypatch, tmp_path, port: int = 8131):
    monkeypatch.setenv("ERPCLAW_BOOKS_LISTEN", f"127.0.0.1:{port}")
    monkeypatch.setenv("ERPCLAW_BOOKS_PUBLIC_URL", f"http://127.0.0.1:{port}")
    monkeypatch.setenv("ERPCLAW_BOOKS_OPEN_PAGE", "1")
    monkeypatch.setenv("ERPCLAW_BOOKS_STATE_DIR", str(tmp_path))
    monkeypatch.delenv("ERPCLAW_BOOKS_TOOLS", raising=False)
    monkeypatch.setenv("ERPCLAW_DATABASE_URL", "postgresql://localhost:5432/books_test")


def test_start_line_prints_the_token_only_to_a_terminal(engine, tmp_path, monkeypatch,
                                                        capsys):
    from erpclaw_books_server import app as app_mod

    _start_env(monkeypatch, tmp_path)
    monkeypatch.setattr(app_mod.db, "make_engine", lambda *args, **kwargs: engine)
    monkeypatch.setattr(app_mod.uvicorn, "run", lambda *args, **kwargs: None)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    assert app_mod.main([]) == 0
    out = capsys.readouterr().out
    assert out.startswith("Open page: http://127.0.0.1:8131/waiting?token=")
    printed = out.strip().split("?token=")[1]
    assert len(printed) == 43
    assert read_open_token(tmp_path / "open-token-8131") == printed


def test_start_line_without_a_terminal_prints_the_file_path(engine, tmp_path, monkeypatch,
                                                            capsys):
    from erpclaw_books_server import app as app_mod

    _start_env(monkeypatch, tmp_path)
    monkeypatch.setattr(app_mod.db, "make_engine", lambda *args, **kwargs: engine)
    monkeypatch.setattr(app_mod.uvicorn, "run", lambda *args, **kwargs: None)
    monkeypatch.setattr("sys.stdout.isatty", lambda: False)
    assert app_mod.main([]) == 0
    out = capsys.readouterr().out
    assert "Open page: http://127.0.0.1:8131/waiting" in out
    assert "token=" not in out
    path = tmp_path / "open-token-8131"
    assert str(path) in out
    token = read_open_token(path)
    assert token and len(token) == 43
    assert token not in out
