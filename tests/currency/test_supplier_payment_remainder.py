"""A foreign payment over two bills leaves no dust.

Each allocation converts at the payment rate on its own, so when the sum of
the per-allocation figures differs from the payment total converted once, the
difference stays in the payable account and the exchange account is wrong.

Example: two bills of 1.00 EUR at 1.10 (1.10 USD each, 2.20 in all), paid
together at 1.105. The total converts once to 2.21; each allocation converts
to 1.11, which add to 2.22. On main the payable keeps a 0.01 credit and the
exchange loss is 0.02 for a real loss of 0.01. After the fix the last
allocation takes the remainder (1.10), so the payable nets to zero and the
loss is 0.01.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, ledger, setup
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.payable_tables import supplier_payable, supplier_payment

TODAY = "2026-11-15"
SUPPLIER = "Berlin Supplier"
BILL_DATE = "2026-11-05"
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
            "name": "Remainder Supplier Co", "currency": "USD",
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


def _payable(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(supplier_payable).where(
            supplier_payable.c.source_type == "supplier_bill",
            supplier_payable.c.source_number == number)).mappings().one())


def _entries(eng, voucher_type, voucher_id):
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        posting = ledger.posting_for_voucher(ctx, voucher_type, voucher_id)
        rows = conn.execute(select(m.ledger_entry).where(
            m.ledger_entry.c.posting_id == posting["id"]).order_by(
            m.ledger_entry.c.line_no)).mappings().all()
        accounts = {r["id"]: (r["number"], r["name"]) for r in conn.execute(select(m.account)).mappings()}
        return posting, [dict(r) for r in rows], accounts


def _party_functional(eng, supplier_id):
    """The supplier's payable balance in books money, over the whole ledger
    (credit less debit: what is still owed)."""
    with eng.connect() as conn:
        rows = conn.execute(select(m.ledger_entry).join(
            m.account, m.account.c.id == m.ledger_entry.c.account_id).where(
            m.account.c.account_type == "payable",
            m.ledger_entry.c.party_id == supplier_id)).mappings().all()
        return sum((r["functional_credit"] - r["functional_debit"] for r in rows), Decimal("0"))


def _exchange_net(eng):
    """The realised exchange account's net in books money (debit less credit)."""
    with eng.connect() as conn:
        rows = conn.execute(select(m.ledger_entry).join(
            m.account, m.account.c.id == m.ledger_entry.c.account_id).where(
            m.account.c.number == "6810")).mappings().all()
        return sum((r["functional_debit"] - r["functional_credit"] for r in rows), Decimal("0"))


def test_foreign_payment_over_two_bills_leaves_no_dust(books):
    eng, owner = books
    numbers = []
    for _ in range(2):
        card = door.act(eng, "record_bill", {
            "supplier": SUPPLIER,
            "lines": [{"account": "Electricity", "amount": "1.00"}],
            "date": BILL_DATE, "currency": "EUR", "rate": "1.10"}, owner)
        assert card["kind"] == "card", card
        posted = door.approve(eng, card["card_id"], card["digest"], owner)
        assert posted["kind"] == "posted", posted
        numbers.append(posted["data"]["number"])
    assert _payable(eng, numbers[0])["functional_outstanding"] == Decimal("1.10")
    assert _payable(eng, numbers[1])["functional_outstanding"] == Decimal("1.10")

    card = door.act(eng, "pay_supplier", {
        "supplier": SUPPLIER, "amount": "2.00",
        "currency": "EUR", "rate": "1.105", "date": PAY_DAY}, owner)
    assert card["kind"] == "card", card
    losses = [row for row in card["rows"] if row["label"] == "Exchange loss"]
    assert len(losses) == 1, [row for row in card["rows"]]
    assert losses[0]["value"] == "0.01 USD"
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"].count("exchange loss") == 1, posted["text"]

    for number in numbers:
        item = _payable(eng, number)
        assert item["outstanding"] == Decimal("0.00")
        assert item["functional_outstanding"] == Decimal("0.00")
        assert item["status"] == "paid"

    with eng.connect() as conn:
        pay = dict(conn.execute(select(supplier_payment).where(
            supplier_payment.c.number == posted["data"]["number"])).mappings().one())
    assert pay["functional_amount"] == Decimal("2.21")
    _, lines, accounts = _entries(eng, "supplier_payment", pay["id"])
    assert len(lines) == 4, [(accounts[r["account_id"]][0], r["debit"], r["credit"],
                              r["functional_debit"], r["functional_credit"]) for r in lines]
    by_account: dict = {}
    for row in lines:
        by_account.setdefault(accounts[row["account_id"]][0], []).append(row)
    assert by_account["1100"][0]["credit"] == Decimal("2.21")
    main = next(r for r in by_account["2100"] if r["currency"] == "EUR")
    assert (main["debit"], main["functional_debit"]) == (Decimal("2.00"), Decimal("2.21"))
    assert main["party_id"] is not None
    extra = next(r for r in by_account["2100"] if r["currency"] == "USD")
    assert (extra["credit"], extra["functional_credit"]) == (Decimal("0.01"), Decimal("0.01"))
    assert by_account["6810"][0]["debit"] == Decimal("0.01")

    assert _party_functional(eng, pay["supplier_id"]) == Decimal("0.00")
    assert _exchange_net(eng) == Decimal("0.01")
