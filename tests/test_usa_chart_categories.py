"""New US books get the chart of standard categories under ERPClaw's own numbers. Through the door.

The owner sets up books in the USA and lists the chart: the accounts that fill the standard categories the chart
lacked (owner's capital and draws, interest and income tax expense) are there, and the accounts that already had a
number keep it. The contra accounts carry their own normal side, and a credit note in US books that gives back no tax
posts the return to 4130 Sales Returns, as in every other book, not to 4100 Sales: on an invoice with no tax, and on
the untaxed line of an invoice with a taxed line too. One that gives back tax posts to 4100 Sales, as a taxed invoice
does.
"""
from __future__ import annotations

import sys

import pytest
from sqlalchemy import select

import erpclaw_reports
from erpclaw_core import db, door, setup
from erpclaw_core import models as m

from conftest import drop_everything, empty_books

sys.modules.setdefault("erpclaw_reports.__init__", erpclaw_reports)  # as in test_usa_setup.py

# number: (name, role, normal side) for the rows whose side or role is not the root's default
CONTRA = {
    "1210": ("Allowance for Doubtful Accounts", None, "credit"),
    "1490": ("Accumulated Depreciation", "accumulated_depreciation", "credit"),
    "3210": ("Dividends and Distributions", None, "debit"),
    "3220": ("Owner's Draws", None, "debit"),
    "4120": ("Discounts Given", None, "debit"),
    "4130": ("Sales Returns", "sales_returns", "debit"),
}


@pytest.fixture
def us_books():
    eng = empty_books()
    setup.create_own_books(eng)
    db.mark_demo(eng, db.EVAL_MARK)
    owner = door.person(eng)
    try:
        card = door.act(eng, "set_up_company", {"name": "US Co", "currency": "USD", "country": "US"}, owner)
        assert card["kind"] == "card", card
        assert {r["label"]: r["value"] for r in card["rows"]}["Chart"] == "US chart: about 60 accounts"
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _play(eng, owner, action, fields) -> dict:
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _listed(eng, owner, group: str) -> list[str]:
    out = door.act(eng, "list_accounts", {"group": group}, owner)
    assert out["kind"] == "read", out
    return [line.strip() for line in out["text"].splitlines()[1:]]


def test_us_books_hold_the_standard_categories_and_post_returns_to_sales_returns(us_books):
    eng, owner = us_books
    assert _listed(eng, owner, "3000") == [
        "3000 Equity", "3100 Retained Earnings", "3110 Common Stock", "3120 Additional Paid-in Capital",
        "3130 Owner's Capital", "3210 Dividends and Distributions", "3220 Owner's Draws",
        "3900 Opening Balance Equity"]
    expenses = _listed(eng, owner, "6000")
    for line in ("6110 Salaries and Wages", "6120 Payroll Taxes", "6130 Employee Benefits", "6830 Bad Debt Expense",
                 "6850 Interest Expense", "6860 Income Tax Expense", "6900 Rounding"):
        assert line in expenses, line
    assert "2320 Long-term Loans Payable" in _listed(eng, owner, "2000")
    with eng.connect() as conn:
        leaves = {r.number: (r.name, r.account_type, r.normal_side) for r in conn.execute(select(m.account).where(
            m.account.c.is_group.is_(False), ~m.account.c.number.between("2210", "2299")))}
    assert len(leaves) == 62
    assert {number: leaves[number] for number in CONTRA} == CONTRA

    _play(eng, owner, "add_customer", {"name": "Acme Corporation"})
    _play(eng, owner, "add_item", {"name": "Consulting", "price": "120.00", "unit": "hour", "kind": "service"})
    invoice = _play(eng, owner, "create_invoice", {
        "customer": "Acme Corporation", "items": [{"item": "Consulting", "quantity": "2", "rate": "120.00"}]})
    note = _play(eng, owner, "create_credit_note", {"invoice": invoice["data"]["number"], "everything": True})
    lines = [line for posting in note["ledger"] for line in posting["lines"]]
    assert sorted((line["account"], line["name"], line["side"], line["amount"]) for line in lines) == [
        ("1200", "Accounts Receivable", "credit", "240.00"), ("4130", "Sales Returns", "debit", "240.00")], lines

    # a credit note on a taxed invoice mirrors the invoice: its income leg goes back to 4100 Sales, with the tax
    _play(eng, owner, "add_tax_rate", {"name": "Ohio 5.75%", "kind": "sale", "rate": "5.75"})
    taxed = _play(eng, owner, "create_invoice", {
        "customer": "Acme Corporation",
        "items": [{"item": "Consulting", "quantity": "1", "rate": "100.00", "taxes": ["Ohio 5.75%"]}]})
    sold = [line for posting in taxed["ledger"] for line in posting["lines"]]
    assert ("4100", "credit", "100.00") in [(line["account"], line["side"], line["amount"]) for line in sold], sold
    note = _play(eng, owner, "create_credit_note", {"invoice": taxed["data"]["number"], "everything": True})
    lines = [line for posting in note["ledger"] for line in posting["lines"]]
    assert sorted((line["account"], line["side"], line["amount"]) for line in lines) == [
        ("1200", "credit", "105.75"), ("2210", "debit", "5.75"), ("4100", "debit", "100.00")], lines

    # a credit note that gives back no tax goes to 4130, also on an invoice with a taxed line: here it credits only
    # the untaxed line 2, so nothing of the tax comes back
    mixed = _play(eng, owner, "create_invoice", {
        "customer": "Acme Corporation",
        "items": [{"item": "Consulting", "quantity": "1", "rate": "100.00", "taxes": ["Ohio 5.75%"]},
                  {"item": "Consulting", "quantity": "1", "rate": "50.00"}]})
    sold = [(line["account"], line["side"], line["amount"]) for posting in mixed["ledger"] for line in posting["lines"]]
    assert ("2210", "credit", "5.75") in sold and ("4100", "credit", "150.00") in sold, sold
    note = _play(eng, owner, "create_credit_note", {
        "invoice": mixed["data"]["number"], "items": [{"item": "Consulting", "quantity": "1", "line": 2}]})
    lines = [line for posting in note["ledger"] for line in posting["lines"]]
    assert sorted((line["account"], line["side"], line["amount"]) for line in lines) == [
        ("1200", "credit", "50.00"), ("4130", "debit", "50.00")], lines
