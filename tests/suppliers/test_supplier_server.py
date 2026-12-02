"""The supplier cards through the books server's tool call, and what the model is offered."""
from __future__ import annotations

import asyncio
import json

import pytest
from mcp import Client
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_books_server.app import build_app
from erpclaw_books_server.settings import Settings
from erpclaw_core import db, door, setup
from erpclaw_core import models as m

TODAY = "2026-11-15"
SESSION = "s-supplier-server"


def _session(tag: str) -> str:
    """One conversation per tool call: a waiting card stops later calls of its own session."""
    return f"{SESSION}-{tag}"


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Server Test Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _built(engine, person):
    settings = Settings(listen="127.0.0.1:8001", host="127.0.0.1", port=8001,
                        public_url="http://127.0.0.1:8001", tools=None,
                        link_request="off", open_page=True, open_token="5" * 43)
    return build_app(engine, settings=settings, person_resolver=lambda ctx: person)


def _meta(session: str):
    return {"ai.opencode/sessionID": session}


async def _tools(built) -> dict:
    async with Client(built.mcp_server, mode="legacy") as client:
        listed = await client.list_tools()
    return {tool.name: tool.input_schema for tool in listed.tools}


async def _call(built, name, args, session: str) -> dict:
    async with Client(built.mcp_server, mode="legacy") as client:
        result = await client.call_tool(name, dict(args), meta=_meta(session))
    assert result.is_error is False
    assert len(result.content) == 1 and result.content[0].type == "text"
    return json.loads(result.content[0].text)


def _card_for(eng, contract):
    """One proposed card's id and digest, by contract: successive proposes can share a timestamp."""
    with eng.connect() as conn:
        row = conn.execute(select(m.approval.c.id, m.approval.c.digest).where(
            m.approval.c.contract == contract).order_by(
            m.approval.c.created_at.desc())).first()
    assert row is not None, contract
    return row[0], row[1]


def test_model_is_offered_the_new_tools_with_integer_days(books):
    eng, owner = books
    offered = asyncio.run(_tools(_built(eng, owner)))
    assert "set_supplier_bank" in offered and "get_supplier" in offered
    assert offered["add_customer"]["properties"]["payment_days"]["type"] == "integer"
    assert offered["add_supplier"]["properties"]["payment_days"]["type"] == "integer"
    assert offered["change_customer"]["properties"]["payment_days"]["type"] == "integer"
    assert offered["change_supplier"]["properties"]["payment_days"]["type"] == "integer"
    assert set(offered["set_supplier_bank"]["properties"]) >= {
        "supplier", "label", "account_name", "account_number", "iban", "bic"}


def test_add_supplier_and_change_supplier_through_the_server(books):
    eng, owner = books
    built = _built(eng, owner)
    out = asyncio.run(_call(built, "add_supplier", {
        "name": "Acme", "code": "SUP-0007", "currency": "EUR", "payment_days": 30},
        _session("add")))
    assert out["kind"] == "card_waits", out
    card_id, digest = _card_for(eng, "add_supplier")
    posted = door.approve(eng, card_id, digest, owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == "Added Acme as a supplier, code SUP-0007."
    out = asyncio.run(_call(built, "change_supplier", {
        "supplier": "Acme", "on_hold": True, "hold_until": "2026-12-15"},
        _session("change")))
    assert out["kind"] == "card_waits", out
    card_id, digest = _card_for(eng, "change_supplier")
    posted = door.approve(eng, card_id, digest, owner)
    assert posted["kind"] == "posted", posted
    with eng.connect() as conn:
        row = conn.execute(select(m.party).where(m.party.c.name == "Acme")).mappings().one()
    assert row["on_hold"] is True and row["hold_until"].isoformat() == "2026-12-15"


def test_set_supplier_bank_and_get_supplier_through_the_server(books):
    eng, owner = books
    card = door.act(eng, "add_supplier", {"name": "Acme", "payment_days": 30}, owner)
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    built = _built(eng, owner)
    out = asyncio.run(_call(built, "set_supplier_bank", {
        "supplier": "Acme", "label": "main", "iban": "DE75512108001245126199",
        "bic": "BFSWDE33"}, _session("bank")))
    assert out["kind"] == "card_waits", out
    card_id, digest = _card_for(eng, "set_supplier_bank")
    posted = door.approve(eng, card_id, digest, owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == "Set bank account main of Acme."
    out = asyncio.run(_call(built, "get_supplier", {"supplier": "Acme"},
                              _session("read")))
    assert out["kind"] == "read", out
    assert "Acme (SUP-0001)" in out["text"]
    assert "Payment days: 30" in out["text"]
    assert "IBAN DE75 5121 0800 1245 1261 99" in out["text"]
    assert out["data"]["banks"][0]["bic"] == "BFSWDE33"


def test_record_bill_pairs_through_the_server(books):
    eng, owner = books
    card = door.act(eng, "add_supplier", {"name": "City Power", "payment_days": 30}, owner)
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    built = _built(eng, owner)
    out = asyncio.run(_call(built, "record_bill", {
        "supplier": "City Power",
        "lines": [{"account": "Electricity", "amount": "250.00"}],
        "date": "2026-11-10"}, _session("bill")))
    assert out["kind"] == "card_waits", out
    card_id, digest = _card_for(eng, "record_bill")
    with eng.connect() as conn:
        stored = conn.execute(select(m.approval.c.card_json).where(
            m.approval.c.id == card_id)).scalar_one()
    assert "supplier_payment_days" in stored
    posted = door.approve(eng, card_id, digest, owner)
    assert posted["kind"] == "posted", posted
