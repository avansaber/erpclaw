"""tax_0004 recomputes the tax rows of foreign documents stored before the foreign-rows fix.

Before the foreign-rows fix, `tax.compute` worked a foreign document's tax out at the books scale and `tax.store` labelled every
row with the books currency: KWD books with a USD bill kept 3-place rows labelled KWD, and JPY books lost the
cents. Each test stores rows the old way (compute and store run with the books currency, as they did then, so the
posting is the old posting too), puts the tax branch back at tax_0003 and runs the upgrade. The rows are then in
the document's currency and scale, recomputed with today's compute; the ledger is unchanged; and where the
recomputed tax differs from the posted tax, the tax report names the voucher with both figures.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select, text

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, migrate, setup
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.db import metadata
from erpclaw_purchases import tables as pt
from erpclaw_sales import tables as st
from erpclaw_tax import compute
from erpclaw_tax.report import owed_by_tax

TODAY = "2026-11-15"
SUPPLIER = "City Power"
NOVEMBER = {"kind": "from_to", "start": "2026-11-01", "end": "2026-11-30"}


def _play(eng, owner, action, fields):
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


@pytest.fixture
def make_books(monkeypatch, tmp_path):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    replay = tmp_path / "replay_empty" / "api.frankfurter.dev"
    replay.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay_empty"))
    made = []

    def make(currency):
        eng = empty_books()
        made.append(eng)
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _play(eng, owner, "set_up_company", {
            "name": f"{currency} Books Co", "currency": currency, "fiscal_year_start_month": 1,
            "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"})
        for action, fields in (("add_supplier", {"name": SUPPLIER}),
                               ("add_customer", {"name": "Osaka Dental"}),
                               ("add_item", {"name": "Checkup", "price": "50", "kind": "service"}),
                               ("add_tax_rate", {"name": "INPUT10", "kind": "purchase", "rate": "10"}),
                               ("add_tax_rate", {"name": "INPUT65", "kind": "purchase", "rate": "6.5"}),
                               ("add_tax_rate", {"name": "VAT65", "kind": "sale", "rate": "6.5"})):
            _play(eng, owner, action, fields)
        return eng, owner

    yield make
    for eng in made:
        drop_everything(eng)
        eng.dispose()


def _the_old_way():
    """Compute and store as they ran before the foreign-rows fix: the books currency, whatever the document's."""
    patch = pytest.MonkeyPatch()
    patch.setattr(compute, "_document_currency", lambda ctx, said: ctx.currency)
    return patch


def _rows(eng, voucher_type, voucher_id):
    line = metadata.tables["tax_line"]
    with eng.connect() as conn:
        return [(r["line_no"], r["kind"], r["currency"], str(r["base"]), str(r["amount"]))
                for r in conn.execute(select(line).where(
                    line.c.voucher_type == voucher_type, line.c.voucher_id == voucher_id).order_by(
                    line.c.line_no, line.c.kind, line.c.tax_rate_id)).mappings()]


def _ledger(eng):
    with eng.connect() as conn:
        return [dict(r) for r in conn.execute(select(m.ledger_entry).order_by(m.ledger_entry.c.id)).mappings()]


def _upgrade(eng):
    """The tax branch back at tax_0003 (books from before the fix), then the update's migration run."""
    from erpclaw_core.plugins import REGISTRY

    with eng.begin() as conn:
        conn.execute(text("DROP TABLE tax_item"))  # books of that age have no table of items' taxes: tax_0007 makes it
        assert conn.execute(text("UPDATE alembic_version SET version_num = 'tax_0003' "
                                 "WHERE version_num LIKE 'tax\\_%'")).rowcount == 1
        migrate.upgrade_plugin(conn, "tax")
    with eng.connect() as conn:
        head = migrate.branch_scripts(REGISTRY.plugins["tax"].migrations)[0].revision
        tax_rows = sorted(v for v in migrate.applied_revisions(conn) if v.startswith("tax_"))
        assert tax_rows == [head], (tax_rows, head)


def _owed(eng):
    with eng.connect() as conn:
        return {p.name: p for p in owed_by_tax(company_ctx(conn))}


def _bill_id(eng, number):
    with eng.connect() as conn:
        return conn.execute(select(pt.purchase_bill.c.id).where(
            pt.purchase_bill.c.number == number)).scalar_one()


def test_kwd_books_with_a_usd_bill_and_invoice(make_books, monkeypatch):
    eng, owner = make_books("KWD")
    old = _the_old_way()
    bill = _play(eng, owner, "record_bill", {
        "supplier": SUPPLIER, "date": "2026-11-10", "due_date": "2026-12-10", "currency": "USD", "rate": "0.307",
        "lines": [{"account": "Electricity", "amount": "10.07", "taxes": ["INPUT65"]},
                  {"account": "Electricity", "amount": "100.00", "taxes": ["INPUT10"]}]})["data"]["number"]
    invoice = _play(eng, owner, "create_invoice", {
        "customer": "Osaka Dental", "currency": "USD", "rate": "0.307", "discount_amount": "10.00",
        "items": [{"item": "Checkup", "quantity": "1", "rate": "20.07", "taxes": ["VAT65"]}]})["data"]["number"]
    old.undo()
    bill_id = _bill_id(eng, bill)
    with eng.connect() as conn:
        inv_id = conn.execute(select(st.invoice.c.id).where(st.invoice.c.number == invoice)).scalar_one()
    # stored the old way: the books label and the books scale (0.65455 rounded twice: 0.655, then 0.66)
    assert _rows(eng, "supplier_bill", bill_id) == [
        (1, "base", "KWD", "10.070", "10.070"), (1, "tax", "KWD", "10.070", "0.660"),
        (2, "base", "KWD", "100.000", "100.000"), (2, "tax", "KWD", "100.000", "10.000")]
    assert _rows(eng, "sales_invoice", inv_id) == [
        (1, "base", "KWD", "10.070", "10.070"), (1, "tax", "KWD", "10.070", "0.660")]
    ledger_before = _ledger(eng)

    _upgrade(eng)

    assert _rows(eng, "supplier_bill", bill_id) == [
        (1, "base", "USD", "10.07", "10.07"), (1, "tax", "USD", "10.07", "0.65"),
        (2, "base", "USD", "100.00", "100.00"), (2, "tax", "USD", "100.00", "10.00")]
    assert _rows(eng, "sales_invoice", inv_id) == [
        (1, "base", "USD", "10.07", "10.07"), (1, "tax", "USD", "10.07", "0.65")]
    assert _ledger(eng) == ledger_before
    owed = _owed(eng)
    assert owed["INPUT10"].on_bills == Decimal("3.070") and owed["INPUT10"].checks == ()
    assert owed["INPUT65"].on_bills == Decimal("0.200")  # 0.65 USD at 0.307; the posting holds 0.66 USD = 0.203
    assert [(c.number, c.rows, c.ledger) for c in owed["INPUT65"].checks] == [
        (bill, Decimal("0.200"), Decimal("0.203"))]
    assert owed["VAT65"].collected == Decimal("0.200") and owed["VAT65"].base == Decimal("3.091")
    assert [(c.number, c.rows, c.ledger) for c in owed["VAT65"].checks] == [
        (invoice, Decimal("0.200"), Decimal("0.203"))]
    out = door.act(eng, "get_metric", {"metric": "tax_owed", "period": dict(NOVEMBER)}, owner)
    assert out["kind"] == "read", out
    assert f"check {bill}: its tax rows give 0.200, its posting holds 0.203" in out["text"], out["text"]
    assert f"check {invoice}: its tax rows give 0.200, its posting holds 0.203" in out["text"], out["text"]


def test_jpy_books_with_a_usd_bill(make_books, monkeypatch):
    eng, owner = make_books("JPY")
    old = _the_old_way()
    bill = _play(eng, owner, "record_bill", {
        "supplier": SUPPLIER, "date": "2026-11-10", "due_date": "2026-12-10", "currency": "USD", "rate": "150",
        "lines": [{"account": "Electricity", "amount": "100.50", "taxes": ["INPUT10"]}]})["data"]["number"]
    old.undo()
    bill_id = _bill_id(eng, bill)
    # stored the old way: whole yen, the cents lost (100.50 taxed as 101, its tax 10)
    assert _rows(eng, "supplier_bill", bill_id) == [
        (1, "base", "JPY", "101", "101"), (1, "tax", "JPY", "101", "10")]
    assert _owed(eng)["INPUT10"].on_bills == Decimal("10")  # the old report: 10 USD read as 10 yen
    ledger_before = _ledger(eng)

    _upgrade(eng)

    assert _rows(eng, "supplier_bill", bill_id) == [
        (1, "base", "USD", "100.50", "100.50"), (1, "tax", "USD", "100.50", "10.05")]
    assert _ledger(eng) == ledger_before
    owed = _owed(eng)["INPUT10"]
    assert owed.on_bills == Decimal("1508")  # 10.05 USD at 150, half up
    assert [(c.number, c.rows, c.ledger) for c in owed.checks] == [(bill, Decimal("1508"), Decimal("1500"))]


def test_current_foreign_rows_and_home_rows_are_left_alone(make_books, monkeypatch):
    eng, owner = make_books("JPY")
    # the home bill first: a home bill's "owed after" with a foreign item open is covered elsewhere, not here
    home = _play(eng, owner, "record_bill", {
        "supplier": SUPPLIER, "date": "2026-11-10", "due_date": "2026-12-10",
        "lines": [{"account": "Electricity", "amount": "1000", "taxes": ["INPUT10"]}]})["data"]["number"]
    bill = _play(eng, owner, "record_bill", {
        "supplier": SUPPLIER, "date": "2026-11-10", "due_date": "2026-12-10", "currency": "USD", "rate": "150",
        "lines": [{"account": "Electricity", "amount": "100.50", "taxes": ["INPUT10"]}]})["data"]["number"]
    before = (_rows(eng, "supplier_bill", _bill_id(eng, bill)), _rows(eng, "supplier_bill", _bill_id(eng, home)))
    assert before[0] == [(1, "base", "USD", "100.50", "100.50"), (1, "tax", "USD", "100.50", "10.05")]
    _upgrade(eng)
    assert (_rows(eng, "supplier_bill", _bill_id(eng, bill)), _rows(eng, "supplier_bill", _bill_id(eng, home))) \
        == before
    owed = _owed(eng)["INPUT10"]
    assert owed.on_bills == Decimal("1608") and owed.checks == ()  # 1508 + 100
