"""A supplier bill has an undo.

A check of documents with no undo pinned the missing `cancel_bill`
and `delete_draft_bill` and proved the undo needs a purchases migration, a
core migration and a core change. The migration brings them: the actions exist and
work, the status `cancelled` and its guard are in, the mirror voucher type
is admitted, and the bill's payable closes.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, ledger, setup
from erpclaw_core import models as m
from erpclaw_core import payables
from erpclaw_core.common import company_ctx
from erpclaw_core.payable_tables import supplier_payable
from erpclaw_purchases import tables as t

TODAY = "2026-11-17"
SUPPLIER = "City Power"
BILL_DATE = "2026-11-10"
DUE_DATE = "2026-12-10"


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Bill Test Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        card = door.act(eng, "add_supplier", {"name": SUPPLIER}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _record(eng, owner, amount="300.00", submit=True):
    card = door.act(eng, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "Electricity", "amount": amount}],
        "date": BILL_DATE, "due_date": DUE_DATE, "submit": submit}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted["data"]["number"]


def _bill(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(t.purchase_bill).where(
            t.purchase_bill.c.number == number)).mappings().one())


def _company(eng):
    with eng.connect() as conn:
        return conn.execute(select(m.company.c.id)).scalar_one()


def test_bill_undo_actions_do_not_exist(books):
    """Closed: `cancel_bill` and `delete_draft_bill` are actions that post."""
    eng, owner = books
    number = _record(eng, owner)
    out = door.act(eng, "cancel_bill", {"bill": number}, owner)
    assert out["kind"] == "card", out
    assert door.approve(eng, out["card_id"], out["digest"], owner)["kind"] == "posted"
    assert _bill(eng, number)["status"] == "cancelled"
    draft = _record(eng, owner, amount="50.00", submit=False)
    out = door.act(eng, "delete_draft_bill", {"bill": draft}, owner)
    assert out["kind"] == "card", out
    assert door.approve(eng, out["card_id"], out["digest"], owner)["kind"] == "posted"


def test_submitted_bill_keeps_posting_and_open_payable(books):
    """A submitted bill posts and opens its payable item, until it is cancelled."""
    eng, owner = books
    number = _record(eng, owner)
    bill = _bill(eng, number)
    assert bill["status"] == "submitted"
    with eng.connect() as conn:
        assert conn.execute(select(m.posting.c.id).where(
            m.posting.c.voucher_type == "supplier_bill",
            m.posting.c.voucher_id == bill["id"])).first() is not None
        item = dict(conn.execute(select(supplier_payable).where(
            supplier_payable.c.source_type == "supplier_bill",
            supplier_payable.c.source_id == bill["id"])).mappings().one())
    assert item["status"] == "open"
    assert item["outstanding"] == Decimal("300.00")


@pytest.mark.postgres_only("database triggers")
def test_submitted_bill_cannot_become_cancelled(books):
    """Closed: a raw cancel without the mirror is still refused, and the
    proper cancel through the door marks the bill cancelled."""
    eng, owner = books
    bill = _bill(eng, _record(eng, owner))
    with pytest.raises(DBAPIError, match="cancelled only"):
        with eng.begin() as conn:
            conn.execute(t.purchase_bill.update().where(
                t.purchase_bill.c.id == bill["id"]).values(status="cancelled"))
    assert _bill(eng, bill["number"])["status"] == "submitted"
    card = door.act(eng, "cancel_bill", {"bill": bill["number"]}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    assert _bill(eng, bill["number"])["status"] == "cancelled"


@pytest.mark.postgres_only("database triggers")
def test_draft_bill_cannot_be_removed(books):
    """Closed: a draft's lines and the draft delete, while a submitted
    bill's lines still refuse every delete."""
    eng, owner = books
    bill = _bill(eng, _record(eng, owner, amount="50.00", submit=False))
    assert bill["status"] == "draft"
    with eng.connect() as conn:
        assert conn.execute(select(m.posting.c.id).where(
            m.posting.c.voucher_type == "supplier_bill",
            m.posting.c.voucher_id == bill["id"])).first() is None
        line = dict(conn.execute(select(t.purchase_bill_line).where(
            t.purchase_bill_line.c.bill_id == bill["id"])).mappings().one())
    with eng.begin() as conn:
        conn.execute(t.purchase_bill_line.delete().where(
            t.purchase_bill_line.c.id == line["id"]))
        conn.execute(t.purchase_bill.delete().where(
            t.purchase_bill.c.id == bill["id"]))
    with eng.connect() as conn:
        assert conn.execute(select(t.purchase_bill.c.id).where(
            t.purchase_bill.c.id == bill["id"])).first() is None
    submitted = _bill(eng, _record(eng, owner))
    with eng.connect() as conn:
        kept = dict(conn.execute(select(t.purchase_bill_line).where(
            t.purchase_bill_line.c.bill_id == submitted["id"])).mappings().one())
    with pytest.raises(DBAPIError, match="DELETE refused"):
        with eng.begin() as conn:
            conn.execute(t.purchase_bill_line.delete().where(
                t.purchase_bill_line.c.id == kept["id"]))


@pytest.mark.postgres_only("migration history")
def test_bill_reversal_voucher_is_refused(books):
    """Closed: `supplier_bill:reversal` is admitted by the
    payable-source rule in core and by the database backstop."""
    eng, owner = books
    _record(eng, owner)
    cid = _company(eng)
    with eng.connect() as conn:
        ctx = company_ctx(conn, company_id=cid)
        account_id = conn.execute(select(m.account.c.id).where(
            m.account.c.company_id == cid, m.account.c.account_type == "payable")).scalar_one()
        supplier_id = conn.execute(select(m.party.c.id).where(
            m.party.c.company_id == cid, m.party.c.name == SUPPLIER)).scalar_one()
        payables.check_payable_source(
            ctx, "supplier_bill:reversal",
            [ledger.Line(account_id, debit=Decimal("300.00"), party_id=supplier_id)])
        source = conn.execute(text(
            "SELECT pg_get_functiondef(oid) FROM pg_proc "
            "WHERE proname = 'erpclaw_payable_source'")).scalar_one()
    assert "supplier_bill:reversal" in source
    assert "supplier_bill" in source


def test_bill_payable_cannot_close(books):
    """Closed: the bill's open payable item closes through `close_item`."""
    eng, owner = books
    bill = _bill(eng, _record(eng, owner))
    with eng.connect() as conn:
        ctx = company_ctx(conn, company_id=_company(eng))
        item = payables.check_close_item(ctx, "supplier_bill", bill["id"])
    assert item["status"] == "open"
    assert item["outstanding"] == Decimal("300.00")


def test_supplier_payment_can_settle_a_bill(books):
    """A supplier payment settles a bill, so cancelling it refuses with
    `has_payments` and names the payment."""
    eng, owner = books
    number = _record(eng, owner)
    card = door.act(eng, "pay_supplier", {"supplier": SUPPLIER, "amount": "300.00"}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    with eng.connect() as conn:
        item = dict(conn.execute(select(supplier_payable).where(
            supplier_payable.c.source_type == "supplier_bill",
            supplier_payable.c.source_number == number)).mappings().one())
    assert item["status"] == "paid"
    assert item["outstanding"] == Decimal("0.00")
    out = door.act(eng, "cancel_bill", {"bill": number}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "has_payments", out
    assert posted["data"]["number"] in out["text"], out
