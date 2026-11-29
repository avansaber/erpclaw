"""A discount, a write-off and a refund of a foreign invoice refuse, as a credit note does."""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import func, select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m
from erpclaw_sales import tables as t

TODAY = "2026-11-15"
CUSTOMER = "Berlin Dental"
INVOICE_DAY = "2026-11-05"
PAY_DAY = "2026-11-10"


def _setup(monkeypatch, eng, name="Foreign Adjust Co"):
    owner = door.person(eng)
    card = door.act(eng, "set_up_company", {
        "name": name, "currency": "USD",
        "fiscal_year_start_month": 1, "date_order": "MDY",
        "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    for action, fields in (("add_customer", {"name": CUSTOMER}),
                           ("add_item", {"name": "Checkup", "price": "50.00"})):
        card = door.act(eng, action, fields, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    return owner


@pytest.fixture
def books(monkeypatch, tmp_path):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    replay = tmp_path / "replay_empty" / "api.frankfurter.dev"
    replay.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay_empty"))
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = _setup(monkeypatch, eng)
        for rate, day in (("1.085", INVOICE_DAY), ("1.09", PAY_DAY)):
            card = door.act(eng, "set_exchange_rate",
                            {"currency": "EUR", "rate": rate, "date": day}, owner)
            assert card["kind"] == "card", card
            assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _invoice(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(t.invoice).where(
            t.invoice.c.number == number)).mappings().one())


def _payment(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(t.payment).where(
            t.payment.c.number == number)).mappings().one())


def _counts(eng):
    with eng.connect() as conn:
        return {
            "discount": conn.execute(select(func.count()).select_from(t.discount)).scalar(),
            "writeoff": conn.execute(select(func.count()).select_from(t.writeoff)).scalar(),
            "refund": conn.execute(select(func.count()).select_from(t.refund)).scalar(),
            "approval": conn.execute(select(func.count()).select_from(m.approval)).scalar(),
            "posting": conn.execute(select(func.count()).select_from(m.posting)).scalar(),
        }


def _make_eur_invoice(eng, owner, monkeypatch, total="800.00", day=INVOICE_DAY):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, "create_invoice", {
        "customer": CUSTOMER,
        "items": [{"item": "Checkup", "quantity": "1", "rate": total}],
        "currency": "EUR"}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    return posted["data"]["number"]


def test_discount_on_foreign_invoice_refuses(books, monkeypatch):
    eng, owner = books
    number = _make_eur_invoice(eng, owner, monkeypatch)
    inv = _invoice(eng, number)
    assert inv["currency"] == "EUR" and inv["rate"] is not None
    before, owed = _counts(eng), inv["outstanding"]
    out = door.act(eng, "apply_invoice_discount", {"invoice": number, "amount": "10.00"}, owner)
    assert (out["kind"], out["code"], out["text"]) == (
        "refusal", "foreign_discount_unsupported",
        "A discount on a foreign invoice is not in ERPClaw yet."), out
    assert _invoice(eng, number)["outstanding"] == owed
    assert _counts(eng) == before


def test_writeoff_on_foreign_invoice_refuses(books, monkeypatch):
    eng, owner = books
    number = _make_eur_invoice(eng, owner, monkeypatch)
    inv = _invoice(eng, number)
    assert inv["currency"] == "EUR" and inv["rate"] is not None
    before, owed = _counts(eng), inv["outstanding"]
    out = door.act(eng, "write_off_invoice", {"invoice": number, "amount": "10.00"}, owner)
    assert (out["kind"], out["code"], out["text"]) == (
        "refusal", "foreign_writeoff_unsupported",
        "A write-off of a foreign invoice is not in ERPClaw yet."), out
    assert _invoice(eng, number)["outstanding"] == owed
    assert _counts(eng) == before


def test_refund_of_foreign_credit_refuses(books, monkeypatch):
    eng, owner = books
    number = _make_eur_invoice(eng, owner, monkeypatch)
    monkeypatch.setenv("ERPCLAW_TODAY", PAY_DAY)
    card = door.act(eng, "record_payment", {"invoice": number, "amount": "900.00"}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    pay = _payment(eng, posted["data"]["number"])
    assert pay["currency"] == "EUR" and pay["rate"] is not None
    assert pay["unallocated"] == Decimal("100.00")
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    before = _counts(eng)
    out = door.act(eng, "refund_customer", {"customer": CUSTOMER, "amount": "50.00"}, owner)
    assert (out["kind"], out["code"], out["text"]) == (
        "refusal", "foreign_refund_unsupported",
        "A refund of credit in a foreign currency is not in ERPClaw yet."), out
    assert _payment(eng, pay["number"])["unallocated"] == Decimal("100.00")
    assert _counts(eng) == before
