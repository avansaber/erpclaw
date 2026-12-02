"""Invoices take the customer's payment days, through the door and the books server."""
from __future__ import annotations

import asyncio
import json
from datetime import date

import pytest
from mcp import Client
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_books_server.app import build_app
from erpclaw_books_server.settings import Settings
from erpclaw_core import db, door, setup
from erpclaw_core import models as m
from erpclaw_sales import tables as t

TODAY = "2026-11-15"


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Due Test Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        card = door.act(eng, "add_item", {
            "name": "refit", "price": "2000.00", "unit": "each", "kind": "service"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _rows(card):
    return {row["label"]: row for row in card["rows"]}


def _play(eng, owner, action, fields):
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _invoice(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(t.invoice).where(
            t.invoice.c.number == number)).mappings().one())


def _items():
    return [{"item": "refit", "quantity": "1"}]


def test_invoice_due_follows_customer_days(books):
    eng, owner = books
    _play(eng, owner, "add_customer", {"name": "Hooli", "payment_days": 14})
    card = door.act(eng, "create_invoice", {"customer": "Hooli", "items": _items()}, owner)
    assert card["kind"] == "card", card
    assert _rows(card)["Due"]["value"] == "29 Nov 2026"
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert _invoice(eng, posted["data"]["number"])["due_date"] == date(2026, 11, 29)


def test_invoice_without_days_stays_thirty(books):
    eng, owner = books
    _play(eng, owner, "add_customer", {"name": "Hooli"})
    card = door.act(eng, "create_invoice", {"customer": "Hooli", "items": _items()}, owner)
    assert card["kind"] == "card", card
    assert _rows(card)["Due"]["value"] == "15 Dec 2026"
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert _invoice(eng, posted["data"]["number"])["due_date"] == date(2026, 12, 15)


def test_zero_day_customer_invoice_due_on_posting(books):
    eng, owner = books
    _play(eng, owner, "add_customer", {"name": "Hooli", "payment_days": 0})
    card = door.act(eng, "create_invoice", {"customer": "Hooli", "items": _items()}, owner)
    assert card["kind"] == "card", card
    assert _rows(card)["Due"]["value"] == "15 Nov 2026"
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert _invoice(eng, posted["data"]["number"])["due_date"] == date(2026, 11, 15)


def test_order_invoice_due_follows_customer_days(books):
    eng, owner = books
    _play(eng, owner, "add_customer", {"name": "Hooli", "payment_days": 14})
    _card, posted = _play(eng, owner, "create_sales_order", {
        "customer": "Hooli", "items": _items(), "delivery_date": "2026-11-20"})
    order = posted["data"]["number"]
    _play(eng, owner, "deliver_order", {"order": order})
    card = door.act(eng, "create_invoice", {"customer": "Hooli", "order": order}, owner)
    assert card["kind"] == "card", card
    assert _rows(card)["Due"]["value"] == "29 Nov 2026"
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert _invoice(eng, posted["data"]["number"])["due_date"] == date(2026, 11, 29)


def test_estimate_conversion_due_follows_customer_days(books):
    eng, owner = books
    _play(eng, owner, "add_customer", {"name": "Bright Dental", "payment_days": 14})
    _play(eng, owner, "create_estimate",
          {"customer": "Bright Dental", "items": _items()})
    card = door.act(eng, "convert_estimate", {"estimate": "EST-2026-00001"}, owner)
    assert card["kind"] == "card", card
    assert _rows(card)["Due"]["value"] == "29 Nov 2026"
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert _invoice(eng, posted["data"]["number"])["due_date"] == date(2026, 11, 29)


def test_recurring_run_due_follows_customer_days(books, monkeypatch):
    eng, owner = books
    _play(eng, owner, "add_customer", {"name": "Hooli", "payment_days": 14})
    _play(eng, owner, "create_recurring_invoice", {
        "customer": "Hooli", "items": _items(), "unit": "month",
        "start_date": "2026-12-01"})
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-12-01")
    card = door.act(eng, "make_due_invoices", {"date": "2026-12-01"}, owner)
    assert card["kind"] == "card", card
    runs = [row for row in card["rows"] if row["label"] == "Invoice"]
    assert len(runs) == 1
    assert "due 15 Dec 2026" in runs[0]["value"], runs[0]["value"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    with eng.connect() as conn:
        rows = conn.execute(select(t.invoice.c.number, t.invoice.c.due_date)).mappings().all()
    assert [(r["number"], r["due_date"]) for r in rows] == [("INV-2026-00001", date(2026, 12, 15))]


def test_invoice_due_through_the_server(books):
    eng, owner = books
    _play(eng, owner, "add_customer", {"name": "Hooli", "payment_days": 14})
    settings = Settings(listen="127.0.0.1:8001", host="127.0.0.1", port=8001,
                        public_url="http://127.0.0.1:8001", tools=None,
                        link_request="off", open_page=True, open_token="5" * 43)
    built = build_app(eng, settings=settings, person_resolver=lambda ctx: owner)

    async def call():
        async with Client(built.mcp_server, mode="legacy") as client:
            result = await client.call_tool(
                "create_invoice", {"customer": "Hooli", "items": _items()},
                meta={"ai.opencode/sessionID": "s-sales-due"})
        assert result.is_error is False
        return json.loads(result.content[0].text)

    out = asyncio.run(call())
    assert out["kind"] == "card_waits", out
    with eng.connect() as conn:
        stored = conn.execute(select(m.approval.c.card_json).order_by(
            m.approval.c.created_at.desc(), m.approval.c.id.desc())).scalars().first()
    assert "29 Nov 2026" in stored
