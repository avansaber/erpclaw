"""A refund of home credit works while a foreign credit also stands."""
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


def _setup(monkeypatch, eng, name="Home Refund Co"):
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


def _payment(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(t.payment).where(
            t.payment.c.number == number)).mappings().one())


def _payments_of_customer(eng, customer_id):
    with eng.connect() as conn:
        return [dict(r) for r in conn.execute(select(t.payment).where(
            t.payment.c.customer_id == customer_id).order_by(
            t.payment.c.posting_date, t.payment.c.number)).mappings()]


def _counts(eng):
    with eng.connect() as conn:
        return {
            "refund": conn.execute(select(func.count()).select_from(t.refund)).scalar(),
            "approval": conn.execute(select(func.count()).select_from(m.approval)).scalar(),
            "posting": conn.execute(select(func.count()).select_from(m.posting)).scalar(),
        }


def _make_eur_credit(eng, owner, monkeypatch, total="800.00", paid="850.00"):
    """An 800 EUR invoice overpaid to leave 50 EUR of foreign unallocated credit."""
    monkeypatch.setenv("ERPCLAW_TODAY", INVOICE_DAY)
    card = door.act(eng, "create_invoice", {
        "customer": CUSTOMER,
        "items": [{"item": "Checkup", "quantity": "1", "rate": total}],
        "currency": "EUR"}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    number = posted["data"]["number"]
    monkeypatch.setenv("ERPCLAW_TODAY", PAY_DAY)
    card = door.act(eng, "record_payment", {"invoice": number, "amount": paid}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    return posted["data"]["number"]


def _make_home_credit(eng, owner, monkeypatch, amount="100.00", day=TODAY):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, "record_payment", {"customer": CUSTOMER, "amount": amount}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    return posted["data"]["number"]


def test_home_refund_takes_home_credit_only(books, monkeypatch):
    eng, owner = books
    foreign_number = _make_eur_credit(eng, owner, monkeypatch)
    foreign = _payment(eng, foreign_number)
    assert foreign["currency"] == "EUR" and foreign["rate"] is not None
    assert foreign["unallocated"] == Decimal("50.00")
    home_number = _make_home_credit(eng, owner, monkeypatch)
    home = _payment(eng, home_number)
    assert (home["currency"], home["rate"]) == ("USD", None)
    assert home["unallocated"] == Decimal("100.00")

    card = door.act(eng, "refund_customer", {"customer": CUSTOMER, "amount": "60.00"}, owner)
    assert card["kind"] == "card", card
    against = [r["value"] for r in card["rows"] if r["label"] == "Against"]
    assert len(against) == 1, against
    assert home_number in against[0] and foreign_number not in against[0], against
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"]["amount"] == "60.00"
    assert _payment(eng, home_number)["unallocated"] == Decimal("40.00")
    assert _payment(eng, foreign_number)["unallocated"] == Decimal("50.00")
    with eng.connect() as conn:
        refund = dict(conn.execute(select(t.refund).where(
            t.refund.c.number == posted["data"]["number"])).mappings().one())
        allocs = [dict(r) for r in conn.execute(select(t.refund_allocation).where(
            t.refund_allocation.c.refund_id == refund["id"])).mappings()]
    assert refund["currency"] == "USD" and refund["amount"] == Decimal("60.00")
    assert [a["amount"] for a in allocs] == [Decimal("60.00")]
    assert [a["payment_id"] for a in allocs] == [home["id"]]


def test_refund_above_home_credit_names_home_credit(books, monkeypatch):
    eng, owner = books
    foreign_number = _make_eur_credit(eng, owner, monkeypatch)
    home_number = _make_home_credit(eng, owner, monkeypatch)
    assert _payment(eng, home_number)["unallocated"] == Decimal("100.00")
    before = _counts(eng)
    out = door.act(eng, "refund_customer", {"customer": CUSTOMER, "amount": "150.00"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "refund_exceeds_credit", out
    assert out["text"] == (
        "The refund of 150.00 USD is more than the refundable credit 100.00 USD "
        f"for {CUSTOMER}."), out
    assert _payment(eng, home_number)["unallocated"] == Decimal("100.00")
    assert _payment(eng, foreign_number)["unallocated"] == Decimal("50.00")
    assert _counts(eng) == before


def test_foreign_only_credit_still_refuses_foreign(books, monkeypatch):
    eng, owner = books
    foreign_number = _make_eur_credit(eng, owner, monkeypatch)
    pay = _payment(eng, foreign_number)
    assert pay["currency"] == "EUR" and pay["rate"] is not None
    assert pay["unallocated"] == Decimal("50.00")
    before = _counts(eng)
    out = door.act(eng, "refund_customer", {"customer": CUSTOMER, "amount": "30.00"}, owner)
    assert (out["kind"], out["code"], out["text"]) == (
        "refusal", "foreign_refund_unsupported",
        "A refund of credit in a foreign currency is not in ERPClaw yet."), out
    assert _payment(eng, foreign_number)["unallocated"] == Decimal("50.00")
    assert _counts(eng) == before
