"""A foreign invoice with price-included tax books sales at the base.

Review example: 106.00 EUR invoice, 6% included tax (base 100.00, tax 6.00),
rate 1.1. Home books post Dr AR 106 / Cr Sales 100 / Cr tax 6; the foreign
path must post the same figures in EUR, with no phantom exchange line.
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
CUSTOMER = "Berlin Dental"
INVOICE_DAY = "2026-11-05"


def _setup(monkeypatch, eng):
    owner = door.person(eng)
    card = door.act(eng, "set_up_company", {
        "name": "Foreign Included Co", "currency": "USD",
        "fiscal_year_start_month": 1, "date_order": "MDY",
        "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    for action, fields in (("add_customer", {"name": CUSTOMER}),
                           ("add_item", {"name": "Checkup", "price": "50.00"}),
                           ("add_tax_rate", {"name": "VAT6", "kind": "sale", "rate": "6",
                                             "price_included": True})):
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


def _entries(eng, voucher_type, voucher_id):
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        posting = ledger.posting_for_voucher(ctx, voucher_type, voucher_id)
        rows = conn.execute(select(m.ledger_entry).where(
            m.ledger_entry.c.posting_id == posting["id"]).order_by(
            m.ledger_entry.c.line_no)).mappings().all()
        accounts = {r["id"]: r["number"] for r in conn.execute(select(m.account)).mappings()}
        return [dict(r) for r in rows], accounts


def _fields(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", INVOICE_DAY)
    return {"customer": CUSTOMER,
            "items": [{"item": "Checkup", "quantity": "1", "rate": "106.00",
                       "taxes": ["VAT6"]}],
            "currency": "EUR", "rate": "1.1"}


def test_create_and_submit_books_sales_at_the_base(books, monkeypatch):
    eng, owner = books
    card = door.act(eng, "create_invoice", _fields(monkeypatch), owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows["Total"] == "106.00 EUR = 116.60 USD"
    assert rows["Untaxed"] == "100.00 EUR = 110.00 USD"
    assert [b["text"] for b in card["books"]] == [
        "Accounts Receivable (Berlin Dental) +106.00 EUR = 116.60 USD",
        "Sales +100.00 EUR = 110.00 USD",
        "VAT6 +6.00 EUR = 6.60 USD"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    inv = _invoice(eng, posted["data"]["number"])
    assert inv["total"] == Decimal("106.00")
    assert inv["functional_total"] == Decimal("116.60")
    lines, accounts = _entries(eng, "sales_invoice", inv["id"])
    assert len(lines) == 3, [(accounts[r["account_id"]], r["debit"], r["credit"]) for r in lines]
    by_account = {accounts[r["account_id"]]: r for r in lines}
    assert (by_account["1200"]["debit"], by_account["1200"]["functional_debit"]) == (
        Decimal("106.00"), Decimal("116.60"))
    assert (by_account["4100"]["credit"], by_account["4100"]["functional_credit"]) == (
        Decimal("100.00"), Decimal("110.00"))
    assert (by_account["2210"]["credit"], by_account["2210"]["functional_credit"]) == (
        Decimal("6.00"), Decimal("6.60"))


def test_draft_submit_books_sales_at_the_base(books, monkeypatch):
    eng, owner = books
    fields = _fields(monkeypatch)
    fields["submit"] = False
    card = door.act(eng, "create_invoice", fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    number = posted["data"]["number"]
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    card = door.act(eng, "submit_invoice", {"invoice": number}, owner)
    assert card["kind"] == "card", card
    assert [b["text"] for b in card["books"]] == [
        "Accounts Receivable (Berlin Dental) +106.00 EUR = 116.60 USD",
        "Sales +100.00 EUR = 110.00 USD",
        "VAT6 +6.00 EUR = 6.60 USD"]
    done = door.approve(eng, card["card_id"], card["digest"], owner)
    assert done["kind"] == "posted", done
    inv = _invoice(eng, number)
    lines, accounts = _entries(eng, "sales_invoice", inv["id"])
    assert len(lines) == 3, [(accounts[r["account_id"]], r["debit"], r["credit"]) for r in lines]
    by_account = {accounts[r["account_id"]]: r for r in lines}
    assert (by_account["4100"]["credit"], by_account["4100"]["functional_credit"]) == (
        Decimal("100.00"), Decimal("110.00"))
    assert (by_account["2210"]["credit"], by_account["2210"]["functional_credit"]) == (
        Decimal("6.00"), Decimal("6.60"))
