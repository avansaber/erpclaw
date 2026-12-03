"""Books for the order discount tests: a fresh company with two customers and service items, played through
the door. Orders, deliveries and invoices of service items move no stock, so the discount figures show alone."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from erpclaw_core import db, door, setup
from erpclaw_core import models as m
from erpclaw_sales import tables as t

from conftest import drop_everything, empty_books


def _play(eng, owner, action, fields, monkeypatch, day="2026-11-15"):
    """One approved card on the given business day; the tests fail otherwise."""
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _refuse(eng, owner, action, fields):
    refused = door.act(eng, action, dict(fields), owner)
    assert refused["kind"] == "refusal", refused
    return refused


@pytest.fixture
def books(monkeypatch):
    """Made-up books: Harbor Supply in USD, Initech and Pied Piper, Circuit Board at 45.00, Motor Housing Unit
    at 120.00 and Widget at 1.00 (services). Today is 2026-11-15."""
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _play(eng, owner, "set_up_company",
              {"name": "Harbor Supply", "currency": "USD", "fiscal_year_start_month": 1,
               "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"},
              monkeypatch, "2025-01-01")
        for name in ("Initech", "Pied Piper"):
            _play(eng, owner, "add_customer", {"name": name}, monkeypatch, "2025-01-01")
        for name, price in (("Circuit Board", "45.00"), ("Motor Housing Unit", "120.00"), ("Widget", "1.00")):
            _play(eng, owner, "add_item",
                  {"name": name, "price": price, "unit": "each", "kind": "service"},
                  monkeypatch, "2025-01-01")
        monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
        assert door.books_marked(eng) is True
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _rows(card):
    out = {}
    for row in card["rows"]:
        out.setdefault(row["label"], []).extend(row["amounts"])
    return out


def _labels(card):
    return [row["label"] for row in card["rows"]]


def _order(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(t.order).where(t.order.c.number == number)).mappings().one())


def _order_lines(eng, order_id):
    with eng.connect() as conn:
        return [dict(r) for r in conn.execute(select(t.order_line).where(
            t.order_line.c.order_id == order_id).order_by(t.order_line.c.line_no)).mappings()]


def _invoice(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(t.invoice).where(t.invoice.c.number == number)).mappings().one())


def _posting_lines(eng, voucher_type, voucher_id):
    """(account number, side, amount, party name) of a posting, in line order."""
    le, p, a, party = m.ledger_entry, m.posting, m.account, m.party
    with eng.connect() as conn:
        rows = conn.execute(select(a.c.number, le.c.debit, le.c.credit, party.c.name)
                            .join(p, p.c.id == le.c.posting_id).join(a, a.c.id == le.c.account_id)
                            .outerjoin(party, party.c.id == le.c.party_id)
                            .where(p.c.voucher_type == voucher_type, p.c.voucher_id == voucher_id)
                            .order_by(le.c.line_no)).all()
    return [(r.number, "debit" if r.debit else "credit", r.debit or r.credit, r.name) for r in rows]
