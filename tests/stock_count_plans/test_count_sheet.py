"""The count sheet: its model by plan number, and its PDF through the route."""
import asyncio
import json

import pytest

from erpclaw_books_server.app import build_app
from erpclaw_books_server.settings import Settings
from erpclaw_core import administration, door
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.db import read_only
from erpclaw_stock import count_sheet_document as sheet

from count_plan_helpers import DAY, opening, run, stocked, three_lines


def _planned(engine):
    stocked(engine)
    opening(engine, three_lines())
    return run(engine, "plan_stock_count", {"warehouse": "Main Warehouse"}).data["number"]


def test_sheet_model(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    number = _planned(engine)
    with read_only(engine) as conn:
        model = sheet.count_sheet(company_ctx(conn), sheet.CountSheetIn(number=number))
    assert model["kind"] == "count_sheet"
    assert model["title"] == "Count sheet"
    assert model["number"] == number
    assert model["date"] == "2026-11-15"
    assert model["currency"] == "USD"
    assert model["references"] == ["Main Warehouse", "Count each line and write the figure."]
    assert [column["title"] for column in model["table"]["columns"]] == [
        "Item", "Lot", "Bin", "Unit", "Books", "Counted"]
    assert model["table"]["rows"] == [
        {"item": "Circuit Board", "lot": "", "bin": "whole warehouse", "unit": "unit", "books": "40", "counted": ""},
        {"item": "Copper Wire", "lot": "", "bin": "whole warehouse", "unit": "unit", "books": "60", "counted": ""},
        {"item": "Motor Housing Unit", "lot": "", "bin": "whole warehouse", "unit": "unit", "books": "12",
         "counted": ""}]
    assert model["closing"] is False
    assert "money" not in model


def test_unknown_sheet_number(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    stocked(engine)
    with read_only(engine) as conn:
        with pytest.raises(Refusal) as exc:
            sheet.count_sheet(company_ctx(conn), sheet.CountSheetIn(number="CP-2026-00999"))
    assert exc.value.code == "document_unknown"


def _build(engine, person, **overrides):
    from erpclaw_core.approvals import VALID_FOR

    validity = overrides.pop("valid_for", VALID_FOR)
    values = {"listen": "127.0.0.1:8001", "host": "127.0.0.1", "port": 8001,
              "public_url": "http://127.0.0.1:8001", "tools": None,
              "link_request": "auto", "open_page": False}
    values.update(overrides)
    return build_app(engine, settings=Settings(**values),
                     person_resolver=lambda ctx: person, valid_for=validity)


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
    for key, value in answered:
        if key.decode().lower() != "set-cookie":
            hdr_dict[key.decode().lower()] = value.decode()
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
    cookies: dict[str, str] = {}
    for key, value in answered:
        if key.decode().lower() == "set-cookie":
            first = value.decode().split(";", 1)[0].strip()
            if "=" in first:
                name, value = first.split("=", 1)
                cookies[name] = value.strip('"')
    assert "erpclaw_session" in cookies, cookies
    return cookies


def test_sheet_pdf_through_the_route(engine, monkeypatch):
    async def scenario():
        monkeypatch.setenv("ERPCLAW_TODAY", DAY)
        number = _planned(engine)
        owner = door.person(engine)
        built = _build(engine, owner)
        cookies = await _sign_in(built.app, engine, "owner")
        status, hdrs, payload = await _call(built.app, "GET", f"/documents/{number}.pdf", cookies)
        assert status == 200
        assert hdrs["content-type"] == "application/pdf"
        assert hdrs["content-disposition"] == f'inline; filename="Count-Sheet-{number}.pdf"'
        assert payload.startswith(b"%PDF")
        status, _, _ = await _call(built.app, "GET", "/documents/CP-2026-00999.pdf", cookies)
        assert status == 404

    asyncio.run(scenario())
