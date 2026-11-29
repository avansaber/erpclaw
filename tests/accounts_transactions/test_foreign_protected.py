"""A foreign sales document keeps its lines.

The worked example: INV-9 of 800.00 EUR
(868.00 in the books) moved from 4100 to 4200, then cancelled, leaves
4100 at -868.00 and 4200 at +868.00. The fix protects foreign sales
documents the same way as home ones (document_has_undo). Direct sales
lines (not from a real sales document) stay movable.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import accounts, db, door, ledger, setup
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_sales import tables as t

TODAY = "2026-11-15"
CUSTOMER = "Berlin Dental"
INVOICE_DAY = "2026-11-05"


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
            "name": "Foreign Protect Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        for action, fields in (("add_customer", {"name": CUSTOMER}),
                               ("add_customer", {"name": "Hooli"}),
                               ("add_item", {"name": "Checkup", "price": "50.00"})):
            card = door.act(eng, action, fields, owner)
            assert card["kind"] == "card", card
            assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        with eng.begin() as conn:
            accounts.create_account(company_ctx(conn), number="4200", name="Consulting",
                                    root="income", parent="4000", account_type=None)
        monkeypatch.setenv("ERPCLAW_TODAY", INVOICE_DAY)
        card = door.act(eng, "set_exchange_rate",
                        {"currency": "EUR", "rate": "1.085", "date": INVOICE_DAY}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _foreign_invoice(eng, owner):
    card = door.act(eng, "create_invoice", {
        "customer": CUSTOMER,
        "items": [{"item": "Checkup", "quantity": "1", "rate": "800.00"}],
        "currency": "EUR"}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _home_invoice(eng, owner):
    card = door.act(eng, "create_invoice", {
        "customer": "Hooli",
        "items": [{"item": "Checkup", "quantity": "1", "rate": "45.00"}]}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _balance(eng, number, day):
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        return ledger.balance(ctx, ledger.account_by_number(ctx, number)["id"], day)


def test_foreign_invoice_sales_line_refuses_and_cancel_keeps_accounts_right(books):
    eng, owner = books
    posted = _foreign_invoice(eng, owner)
    number = posted["data"]["number"]
    seq = str(posted["ledger"][0]["seq"])
    with eng.connect() as conn:
        inv = dict(conn.execute(select(t.invoice).where(
            t.invoice.c.number == number)).mappings().one())
    assert inv["currency"] == "EUR" and inv["functional_total"] == Decimal("868.00")
    out = door.act(eng, "recategorize_transaction",
                   {"voucher": seq, "line": 2, "account": "4200"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "document_has_undo", out
    assert out["text"] == f"{seq} is an invoice; to fix it, cancel the invoice and record it again.", out
    card = door.act(eng, "cancel_invoice", {"invoice": number}, owner)
    assert card["kind"] == "card", card
    cancelled = door.approve(eng, card["card_id"], card["digest"], owner)
    assert cancelled["kind"] == "posted", cancelled
    end = date(2026, 11, 30)
    assert _balance(eng, "4100", end) == Decimal("0")
    assert _balance(eng, "4200", end) == Decimal("0")
    assert _balance(eng, "1200", end) == Decimal("0")


def test_home_invoice_sales_line_refuses_as_today(books):
    eng, owner = books
    posted = _home_invoice(eng, owner)
    seq = str(posted["ledger"][0]["seq"])
    out = door.act(eng, "recategorize_transaction",
                   {"voucher": seq, "line": 2, "account": "4200"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "document_has_undo", out
    assert out["text"] == f"{seq} is an invoice; to fix it, cancel the invoice and record it again.", out


def _post_direct(eng, voucher, spec):
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        lines = []
        for number, debit, credit, who, extra in spec:
            acc = ledger.account_by_number(ctx, number)
            party_id = None
            if who is not None:
                party_id = ctx.conn.execute(select(m.party.c.id).where(
                    m.party.c.company_id == ctx.company_id, m.party.c.kind == "customer",
                    m.party.c.name == who)).scalar_one()
            lines.append(ledger.Line(acc["id"], debit=Decimal(debit), credit=Decimal(credit),
                                     party_id=party_id, **extra))
        return ledger.post(ctx, date.fromisoformat(INVOICE_DAY), "sales_invoice", voucher, lines).seq


def test_direct_home_sales_line_still_moves(books):
    eng, owner = books
    seq = _post_direct(eng, "INV-2026-00009", [
        ("1200", "100.00", "0.00", CUSTOMER, {}),
        ("4100", "0.00", "100.00", None, {}),
    ])
    card = door.act(eng, "recategorize_transaction",
                    {"voucher": str(seq), "line": 2, "account": "4200"}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert _balance(eng, "4100", date(2026, 11, 30)) == Decimal("0")
    assert _balance(eng, "4200", date(2026, 11, 30)) == Decimal("-100.00")


def test_direct_foreign_sales_line_still_moves_with_mirror(books):
    eng, owner = books
    seq = _post_direct(eng, "INV-2026-00010", [
        ("1200", "800.00", "0.00", CUSTOMER,
         {"currency": "EUR", "rate": Decimal("1.085")}),
        ("4100", "0.00", "800.00", None,
         {"currency": "EUR", "rate": Decimal("1.085")}),
    ])
    card = door.act(eng, "recategorize_transaction",
                    {"voucher": str(seq), "line": 2, "account": "4200"}, owner)
    assert card["kind"] == "card", card
    rows = {row["label"]: row["value"] for row in card["rows"]}
    assert rows["Line"] == "800.00 EUR = 868.00 USD credit on 4100 Sales"
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert _balance(eng, "4100", date(2026, 11, 30)) == Decimal("0")
    assert _balance(eng, "4200", date(2026, 11, 30)) == Decimal("-868.00")
