"""A foreign payment's allocations add up exactly to the payment.

Each allocation converts at the payment rate on its own, so when the sum of
the per-allocation figures differs from the payment total converted once, the
difference stays in the receivable account and the exchange account is wrong.

Two foreign invoices in one foreign payment cannot be built through the door:
a payment in another currency must name its invoice (`foreign_needs_invoice`),
and a named invoice is the only target, so a foreign sales payment holds at
most one invoice allocation. The reachable shape of the same fault is an
overpayment: one allocation plus unallocated credit, where the allocation's
figure plus the credit's figure differs from the total converted once.

Example: invoice 1.00 EUR at 1.10 (booked 1.10 USD). Paid 2.00 EUR at 1.105.
Total converts once to 2.21; the allocation converts to 1.11 and the 1.00
credit converts to 1.11, which add to 2.22. On main the books keep a gain of
0.01 and a receivable credit of 1.10 for a 1.11 credit. After the fix the last
allocation takes the remainder (1.10), so the gain is 0.00 and the credit is
1.11.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, ledger, setup
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_sales import tables as t

TODAY = "2026-11-15"
CUSTOMER = "Acme"
INVOICE_DAY = "2026-11-05"
PAY_DAY = "2026-11-10"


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
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Remainder Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        for action, fields in (("add_customer", {"name": CUSTOMER}),
                               ("add_item", {"name": "Checkup", "price": "50.00"})):
            card = door.act(eng, action, fields, owner)
            assert card["kind"] == "card", card
            assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _rows(card):
    return {row["label"]: row["value"] for row in card["rows"]}


def _invoice(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(t.invoice).where(
            t.invoice.c.number == number)).mappings().one())


def _payment(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(t.payment).where(
            t.payment.c.number == number)).mappings().one())


def _entries(eng, voucher_type, voucher_id):
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        posting = ledger.posting_for_voucher(ctx, voucher_type, voucher_id)
        rows = conn.execute(select(m.ledger_entry).where(
            m.ledger_entry.c.posting_id == posting["id"]).order_by(
            m.ledger_entry.c.line_no)).mappings().all()
        accounts = {r["id"]: (r["number"], r["name"]) for r in conn.execute(select(m.account)).mappings()}
        return posting, [dict(r) for r in rows], accounts


def _party_functional(eng, customer_id):
    """The customer's receivable balance in books money, over the whole ledger."""
    with eng.connect() as conn:
        rows = conn.execute(select(m.ledger_entry).join(
            m.account, m.account.c.id == m.ledger_entry.c.account_id).where(
            m.account.c.account_type == "receivable",
            m.ledger_entry.c.party_id == customer_id)).mappings().all()
        return sum((r["functional_debit"] - r["functional_credit"] for r in rows), Decimal("0"))


def _exchange_net(eng):
    """The realised exchange account's net in books money (debit less credit)."""
    with eng.connect() as conn:
        rows = conn.execute(select(m.ledger_entry).join(
            m.account, m.account.c.id == m.ledger_entry.c.account_id).where(
            m.account.c.number == "6810")).mappings().all()
        return sum((r["functional_debit"] - r["functional_credit"] for r in rows), Decimal("0"))


def test_foreign_overpayment_leaves_no_rounding_dust(books, monkeypatch):
    eng, owner = books
    monkeypatch.setenv("ERPCLAW_TODAY", INVOICE_DAY)
    card = door.act(eng, "create_invoice", {
        "customer": CUSTOMER,
        "items": [{"item": "Checkup", "quantity": "1", "rate": "1.00"}],
        "currency": "EUR", "rate": "1.10"}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    number = posted["data"]["number"]
    assert _invoice(eng, number)["functional_total"] == Decimal("1.10")

    monkeypatch.setenv("ERPCLAW_TODAY", PAY_DAY)
    card = door.act(eng, "record_payment", {
        "invoice": number, "amount": "2.00", "rate": "1.105"}, owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows["Amount received"] == "2.00 EUR = 2.21 USD"
    assert "Exchange gain" not in rows and "Exchange loss" not in rows
    assert rows["Credit left"] == "1.00 EUR = 1.11 USD"
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted

    inv = _invoice(eng, number)
    assert inv["outstanding"] == Decimal("0.00")
    assert inv["functional_outstanding"] == Decimal("0.00")
    assert inv["status"] == "paid"
    pay = _payment(eng, posted["data"]["number"])
    assert pay["unallocated"] == Decimal("1.00")

    _, lines, accounts = _entries(eng, "sales_payment", pay["id"])
    assert len(lines) == 2
    assert (lines[0]["debit"], lines[0]["functional_debit"]) == (Decimal("2.21"), Decimal("2.21"))
    assert accounts[lines[0]["account_id"]][0] == "1100"
    assert (lines[1]["credit"], lines[1]["functional_credit"]) == (Decimal("2.00"), Decimal("2.21"))
    assert accounts[lines[1]["account_id"]][0] == "1200"

    customer_id = inv["customer_id"]
    assert _party_functional(eng, customer_id) == Decimal("-1.11")
    assert _exchange_net(eng) == Decimal("0.00")


def test_foreign_payment_over_two_invoices_is_refused(books, monkeypatch):
    """The review's sales example as written (two invoices, oldest first, foreign) cannot
    be built: a payment in another currency must name its invoice."""
    eng, owner = books
    monkeypatch.setenv("ERPCLAW_TODAY", INVOICE_DAY)
    for _ in range(2):
        card = door.act(eng, "create_invoice", {
            "customer": CUSTOMER,
            "items": [{"item": "Checkup", "quantity": "1", "rate": "1.00"}],
            "currency": "EUR", "rate": "1.10"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    monkeypatch.setenv("ERPCLAW_TODAY", PAY_DAY)
    out = door.act(eng, "record_payment", {
        "customer": CUSTOMER, "amount": "2.00",
        "currency": "EUR", "oldest_first": True}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "foreign_needs_invoice", out
