"""Foreign tax is computed, stored and reported in its own money.

Three shapes: (a) the tax report sums foreign figures as books money while the
liability ledger holds the converted figure; (b) books at fewer minor units
than the invoice currency crash the commit with MoneyError instead of a coded
refusal; (c) compute rounds foreign nets at the books scale. The tax plugin
computes and stores tax in the document's currency, and the report shows the
functional figures that tie to the ledger.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, ledger, setup
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.db import metadata
from erpclaw_sales import tables as t

TODAY = "2026-11-15"
INVOICE_DAY = "2026-11-05"


def _setup_usd(monkeypatch, eng, name="Foreign Tax Co"):
    owner = door.person(eng)
    card = door.act(eng, "set_up_company", {
        "name": name, "currency": "USD",
        "fiscal_year_start_month": 1, "date_order": "MDY",
        "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    for action, fields in (("add_customer", {"name": "Berlin Dental"}),
                           ("add_item", {"name": "Checkup", "price": "50.00"}),
                           ("add_tax_rate", {"name": "VAT", "kind": "sale", "rate": "20"}),
                           ("add_supplier", {"name": "City Power"})):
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
        owner = _setup_usd(monkeypatch, eng)
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _stored_tax(eng, voucher_type, voucher_id):
    line = metadata.tables["tax_line"]
    with eng.connect() as conn:
        return [dict(r) for r in conn.execute(select(line).where(
            line.c.voucher_type == voucher_type,
            line.c.voucher_id == voucher_id).order_by(line.c.kind)).mappings()]


def _liability_functional(eng, voucher_type, voucher_id):
    """The tax liability lines' functional credit on one voucher's posting."""
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        posting = ledger.posting_for_voucher(ctx, voucher_type, voucher_id)
        rows = conn.execute(select(m.ledger_entry).where(
            m.ledger_entry.c.posting_id == posting["id"])).mappings().all()
        numbers = {r["id"]: r["number"] for r in conn.execute(select(m.account)).mappings()}
        return sum((r["functional_credit"] for r in rows
                    if numbers[r["account_id"]] == "2210"), Decimal(0))


def _owed(eng, owner):
    out = door.act(eng, "get_metric", {"metric": "tax_owed"}, owner)
    assert out["kind"] == "read", out
    return out


def test_foreign_invoice_tax_report_ties_to_the_ledger(books, monkeypatch):
    eng, owner = books
    monkeypatch.setenv("ERPCLAW_TODAY", INVOICE_DAY)
    card = door.act(eng, "create_invoice", {
        "customer": "Berlin Dental",
        "items": [{"item": "Checkup", "quantity": "1", "rate": "270.00", "taxes": ["VAT"]}],
        "currency": "EUR", "rate": "1.1"}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    with eng.connect() as conn:
        inv = dict(conn.execute(select(t.invoice).where(
            t.invoice.c.number == posted["data"]["number"])).mappings().one())
    stored = _stored_tax(eng, "sales_invoice", inv["id"])
    assert [(r["kind"], r["currency"], r["base"], r["amount"]) for r in stored] == [
        ("base", "EUR", Decimal("270.00"), Decimal("270.00")),
        ("tax", "EUR", Decimal("270.00"), Decimal("54.00"))]
    assert _liability_functional(eng, "sales_invoice", inv["id"]) == Decimal("59.40")
    out = _owed(eng, owner)
    assert out["data"]["value"] == "59.40", out
    assert "collected 59.40 on base 297.00" in out["text"], out["text"]


def test_smaller_scale_books_keep_foreign_tax(books, monkeypatch):
    """JPY books with a USD invoice tax of 10.50: no crash, report converts."""
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
        card = door.act(eng, "set_up_company", {
            "name": "JPY Books Co", "currency": "JPY",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        for action, fields in (("add_customer", {"name": "Osaka Dental"}),
                               ("add_item", {"name": "Checkup", "price": "50"}),
                               ("add_tax_rate", {"name": "STX", "kind": "sale", "rate": "10"})):
            card = door.act(eng, action, fields, owner)
            assert card["kind"] == "card", card
            assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        monkeypatch.setenv("ERPCLAW_TODAY", INVOICE_DAY)
        card = door.act(eng, "create_invoice", {
            "customer": "Osaka Dental",
            "items": [{"item": "Checkup", "quantity": "1", "rate": "105.00", "taxes": ["STX"]}],
            "currency": "USD", "rate": "150"}, owner)
        assert card["kind"] == "card", card
        posted = door.approve(eng, card["card_id"], card["digest"], owner)
        assert posted["kind"] == "posted", posted
        monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
        out = door.act(eng, "get_metric", {"metric": "tax_owed"}, owner)
        assert out["kind"] == "read", out
        # 10.50 USD at 150 = 1575 JPY collected on base 15750 JPY
        assert out["data"]["value"] == "1575", out
    finally:
        drop_everything(eng)
        eng.dispose()


def test_foreign_bill_tax_report_ties_to_the_ledger(books, monkeypatch):
    eng, owner = books
    card = door.act(eng, "add_tax_rate", {"name": "PTAX", "kind": "purchase", "rate": "20"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    monkeypatch.setenv("ERPCLAW_TODAY", INVOICE_DAY)
    card = door.act(eng, "record_bill", {
        "supplier": "City Power",
        "lines": [{"account": "Electricity", "amount": "270.00", "taxes": ["PTAX"]}],
        "currency": "EUR", "rate": "1.1"}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    out = _owed(eng, owner)
    assert out["data"]["value"] == "-59.40", out
    assert "PTAX" in out["text"]
