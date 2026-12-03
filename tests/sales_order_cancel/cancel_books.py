"""Books for the sales order cancel tests: a fresh company with two customers, two service items and one stock
item with none received, played through the door. Today is 2026-11-15.
"""
from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import select

from erpclaw_core import approvals, db, door, setup
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import REGISTRY
from erpclaw_sales import tables as t

from conftest import drop_everything, empty_books

DAY = date(2026, 11, 15)
CANCEL = "cancel_sales_order"


def play(eng, owner, action, fields, monkeypatch, day="2026-11-15"):
    """One approved card on the given business day; the tests fail otherwise."""
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def refuse(eng, owner, action, fields):
    """One refused action; the tests fail otherwise."""
    refused = door.act(eng, action, dict(fields), owner)
    assert refused["kind"] == "refusal", refused
    return refused


def take_order(eng, owner, monkeypatch, customer, item, quantity, delivery_date):
    """One approved sales order of one line; its number."""
    _, posted = play(eng, owner, "create_sales_order",
                     {"customer": customer, "items": [{"item": item, "quantity": quantity}],
                      "delivery_date": delivery_date}, monkeypatch)
    return posted["data"]["number"]


def cancel_card(eng, company, number):
    """The cancel's card proposed through the approvals, for the company's books."""
    return approvals.propose(eng, REGISTRY.contracts[CANCEL], {"order": number}, company_id=company)


@pytest.fixture
def books(monkeypatch):
    """Made-up books: Copperfield Supply in USD, Acme Corporation and Hooli, Motor Housing Unit at 120.00 and
    Copper Wire at 28.00 (services), Steel Beam at 50.00 (kept in stock, none received)."""
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        play(eng, owner, "set_up_company",
             {"name": "Copperfield Supply", "currency": "USD", "fiscal_year_start_month": 1,
              "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"},
             monkeypatch, "2025-01-01")
        for name in ("Acme Corporation", "Hooli"):
            play(eng, owner, "add_customer", {"name": name}, monkeypatch, "2025-01-01")
        for name, price in (("Motor Housing Unit", "120.00"), ("Copper Wire", "28.00")):
            play(eng, owner, "add_item", {"name": name, "price": price, "unit": "each", "kind": "service"},
                 monkeypatch, "2025-01-01")
        play(eng, owner, "add_item", {"name": "Steel Beam", "price": "50.00", "unit": "each", "kind": "stock",
                                      "valuation_method": "moving_average"}, monkeypatch, "2025-01-01")
        monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
        assert door.books_marked(eng) is True
        with eng.connect() as conn:
            company = conn.execute(select(m.company.c.id)).scalar_one()
        yield eng, owner, company
    finally:
        drop_everything(eng)
        eng.dispose()


def ctx_of(conn, company, day=DAY):
    return company_ctx(conn, company_id=company, business_date=day)


def order_row(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(t.order).where(t.order.c.number == number)).mappings().one())


def order_rows(eng):
    with eng.connect() as conn:
        return [dict(r) for r in conn.execute(select(t.order).order_by(t.order.c.number)).mappings()]


def item_row(eng, company, name):
    with eng.connect() as conn:
        return dict(conn.execute(select(m.item).where(
            m.item.c.company_id == company, m.item.c.name == name)).mappings().one())
