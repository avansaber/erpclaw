"""Books for the order and delivery document tests: the base books (Stark Manufacturing, its customers, and
Copper Wire at 28.00 and Circuit Board at 45.00 as service items), today 15 Nov 2026, played through the door."""
from __future__ import annotations

import asyncio
import json

import pytest

from erpclaw_books_server.app import build_app
from erpclaw_books_server.settings import Settings
from erpclaw_core import administration, door

TODAY = "2026-11-15"


@pytest.fixture
def books(base_books, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    return base_books, door.person(base_books)


def play(eng, owner, action: str, fields: dict) -> dict:
    """One approved card; the test fails otherwise. The posted answer."""
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def read(eng, owner, action: str, fields: dict) -> dict:
    out = door.act(eng, action, dict(fields), owner)
    assert out["kind"] == "read", out
    return out


def refuse(eng, owner, action: str, fields: dict) -> dict:
    out = door.act(eng, action, dict(fields), owner)
    assert out["kind"] == "refusal", out
    return out


def take_order(eng, owner, items: list[tuple[str, str]], delivery_date: str = "2026-11-22",
               customer: str = "Initech", **extra) -> str:
    """A sales order for (item, quantity) pairs; its number."""
    posted = play(eng, owner, "create_sales_order",
                  {"customer": customer, "items": [{"item": i, "quantity": q} for i, q in items],
                   "delivery_date": delivery_date, **extra})
    return posted["data"]["number"]


def deliver(eng, owner, order: str, items: list[tuple[str, str]] | None = None) -> str:
    """A delivery of the order, the rest of it when no items are named; its number."""
    fields: dict = {"order": order}
    if items is not None:
        fields["items"] = [{"item": i, "quantity": q} for i, q in items]
    return play(eng, owner, "deliver_order", fields)["data"]["number"]


async def _call(app, method: str, path: str, body: bytes = b"", cookie: str | None = None):
    messages: list = []
    headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
    if cookie is not None:
        headers.append((b"cookie", f"erpclaw_session={cookie}".encode()))
    scope = {"type": "http", "http_version": "1.1", "method": method, "scheme": "http", "path": path,
             "raw_path": path.encode(), "query_string": b"", "headers": headers,
             "client": ("testclient", 50000), "server": ("testserver", 80)}
    sent = [body]

    async def receive():
        return {"type": "http.request", "body": sent.pop() if sent else b"", "more_body": False}

    async def send(message):
        messages.append(message)

    await app(scope, receive, send)
    start = next(m for m in messages if m["type"] == "http.response.start")
    answered = [(k.decode().lower(), v.decode()) for k, v in start.get("headers", [])]
    payload = b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body")
    return start["status"], answered, payload


def get_page(eng, path: str) -> tuple[int, dict, bytes]:
    """One GET on the books server by the owner, signed in with a fresh code: status, headers, body."""
    settings = Settings(listen="127.0.0.1:8001", host="127.0.0.1", port=8001, public_url="http://127.0.0.1:8001",
                        tools=None, link_request="auto", open_page=False)
    app = build_app(eng, settings=settings, person_resolver=lambda ctx: door.person(eng)).app
    with eng.begin() as conn:
        code = administration.mint_sign_in_code(conn, "owner", "owner")

    async def scenario():
        status, answered, payload = await _call(app, "POST", "/api/sign-in",
                                                json.dumps({"name": "owner", "code": code}).encode())
        assert status == 200, payload
        cookie = next(v.split(";", 1)[0].split("=", 1)[1].strip('"') for k, v in answered
                      if k == "set-cookie" and v.startswith("erpclaw_session="))
        return await _call(app, "GET", path, cookie=cookie)

    status, answered, payload = asyncio.run(scenario())
    return status, dict(answered), payload
