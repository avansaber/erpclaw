"""Counts and write-offs through real cards on real books.

Old lines keep today's cards, figures and postings, through propose and
approve. New fields on untracked items are refused with their codes; a count
then cancels through the stock cancel, which mirrors its entries. Money
outputs are asserted in yen and dinars on Books-helper companies.
"""
import sys
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "stock"))

from erpclaw_core import approvals, models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import REGISTRY
from erpclaw_stock import service as stock
from erpclaw_stock import tables as t
from stock_fixtures import Books

D = Decimal
DAY = "2026-10-26"


def _commit(engine, name, args, company_id=None):
    kw = {"company_id": company_id} if company_id else {}
    card = approvals.propose(engine, REGISTRY.contracts[name], args, **kw)
    assert card.status == "card", (card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    return out


def _stocked(engine):
    """Copper Wire kept in stock in Main Store; returns the warehouse name."""
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        stock.create_warehouse(ctx, "Main Store", default=True)
        item = conn.execute(select(m.item.c.id).where(
            m.item.c.company_id == ctx.company_id, m.item.c.name == "Copper Wire")).scalar_one()
        stock.make_stock_item(ctx, item, "moving_average")
    return "Main Store"


def _ledger(engine, company_id, number):
    with engine.connect() as conn:
        postings = conn.execute(select(m.posting.c.id).where(
            m.posting.c.company_id == company_id,
            m.posting.c.voucher_id.in_(select(t.voucher.c.id).where(
                t.voucher.c.company_id == company_id, t.voucher.c.number == number)))).scalars().all()
        rows = conn.execute(select(m.ledger_entry.c.account_id, m.ledger_entry.c.debit,
                                   m.ledger_entry.c.credit).where(
            m.ledger_entry.c.posting_id.in_(postings)).order_by(m.ledger_entry.c.id)).all()
        accounts = dict(conn.execute(select(m.account.c.id, m.account.c.number).where(
            m.account.c.company_id == company_id)).all())
    return sorted(((accounts[a], debit, credit) for a, debit, credit in rows), key=lambda r: r[0])


def _on_hand(engine, company_id, item_name, warehouse_name):
    with engine.connect() as conn:
        item = conn.execute(select(m.item.c.id).where(
            m.item.c.company_id == company_id, m.item.c.name == item_name)).scalar_one()
        wh = conn.execute(select(t.warehouse.c.id).where(
            t.warehouse.c.company_id == company_id, t.warehouse.c.name == warehouse_name)).scalar_one()
        head = conn.execute(select(t.head.c.qty, t.head.c.value).where(
            t.head.c.company_id == company_id, t.head.c.item_id == item,
            t.head.c.warehouse_id == wh)).one()
    return head


def test_old_count_keeps_card_and_posting(engine):
    warehouse = _stocked(engine)
    _commit(engine, "record_opening_stock", {"lines": [
        {"item": "Copper Wire", "warehouse": warehouse, "quantity": "10", "rate": "20.00"}]})
    card = approvals.propose(engine, REGISTRY.contracts["record_stock_count"], {"lines": [
        {"item": "Copper Wire", "warehouse": warehouse, "counted": "9"}]})
    assert card.status == "card"
    lines = dict(card.card["lines"])
    assert lines["Copper Wire"] == ("Main Store: books 10, counted 9, difference -1 unit, "
                                    "value 20.00 USD; moving-average cost")
    assert card.card["books"] == ["5200 Stock Adjustment: debit 20.00 USD",
                                  "1300 Inventory: credit 20.00 USD"]
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out.text
    assert out.data["adjustments"] == 1 and out.data["voucher_type"] == "stock_count"
    with engine.connect() as conn:
        company_id = conn.execute(select(m.company.c.id)).scalar_one()
    assert _ledger(engine, company_id, out.data["number"]) == [("1300", D("0.00"), D("20.00")),
                                                               ("5200", D("20.00"), D("0.00"))]
    assert tuple(_on_hand(engine, company_id, "Copper Wire", warehouse)) == (D(9), D("180.00"))


def test_old_write_off_keeps_card_and_posting(engine):
    warehouse = _stocked(engine)
    _commit(engine, "record_opening_stock", {"lines": [
        {"item": "Copper Wire", "warehouse": warehouse, "quantity": "10", "rate": "20.00"}]})
    card = approvals.propose(engine, REGISTRY.contracts["write_off_stock"],
                             {"item": "Copper Wire", "quantity": "2", "reason": "damaged in storage"})
    lines = dict(card.card["lines"])
    assert lines["Copper Wire"] == "2 unit from Main Store (10 on hand)"
    assert lines["Stock cost"] == "Moving average: 40.00 USD"
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out.text
    with engine.connect() as conn:
        company_id = conn.execute(select(m.company.c.id)).scalar_one()
    assert _ledger(engine, company_id, out.data["number"]) == [("1300", D("0.00"), D("40.00")),
                                                               ("5210", D("40.00"), D("0.00"))]
    assert tuple(_on_hand(engine, company_id, "Copper Wire", warehouse)) == (D(8), D("160.00"))


def test_new_fields_on_untracked_items_are_refused(engine):
    warehouse = _stocked(engine)
    _commit(engine, "record_opening_stock", {"lines": [
        {"item": "Copper Wire", "warehouse": warehouse, "quantity": "10", "rate": "20.00"}]})
    with pytest.raises(Refusal) as exc:
        approvals.propose(engine, REGISTRY.contracts["record_stock_count"], {"lines": [
            {"item": "Copper Wire", "warehouse": warehouse, "counted": "9", "lot": "K-7"}]})
    assert exc.value.code == "lot_not_tracked"
    assert "Copper Wire" in exc.value.message and "K-7" in exc.value.message
    with pytest.raises(Refusal) as exc:
        approvals.propose(engine, REGISTRY.contracts["write_off_stock"],
                          {"item": "Copper Wire", "quantity": "1", "lot": "K-7"})
    assert exc.value.code == "lot_not_tracked"
    with pytest.raises(Refusal) as exc:
        approvals.propose(engine, REGISTRY.contracts["write_off_stock"],
                          {"item": "Copper Wire", "quantity": "1", "serial": "S-1"})
    assert exc.value.code == "serial_not_tracked"
    assert "Copper Wire" in exc.value.message and "S-1" in exc.value.message
    with pytest.raises(Refusal) as exc:
        approvals.propose(engine, REGISTRY.contracts["record_stock_count"], {"lines": [
            {"counted": "9", "scan": "5901234123457"}]})
    assert exc.value.code == "scan_unknown"
    with pytest.raises(Refusal) as exc:
        approvals.propose(engine, REGISTRY.contracts["write_off_stock"],
                          {"item": "Copper Wire", "quantity": "1", "unit": "crate"})
    assert exc.value.code == "unit_unknown"


def test_count_in_the_stock_unit_posts_like_the_typed_count(engine):
    from erpclaw_stock import count_stock
    warehouse = _stocked(engine)
    _commit(engine, "record_opening_stock", {"lines": [
        {"item": "Copper Wire", "warehouse": warehouse, "quantity": "10", "rate": "20.00"}]})
    with engine.connect() as conn:
        unit = conn.execute(select(m.item.c.unit).where(
            m.item.c.name == "Copper Wire")).scalar_one()
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        plain = count_stock.plan_count(ctx, count_stock.RecordStockCount.model_validate({"lines": [
            {"item": "Copper Wire", "warehouse": warehouse, "counted": "9"}]}))
        said = count_stock.plan_count(ctx, count_stock.RecordStockCount.model_validate({"lines": [
            {"item": "Copper Wire", "warehouse": warehouse, "counted": "9", "unit": unit}]}))
    assert (said.observations[0].books_qty, said.observations[0].counted,
            said.observations[0].difference) == (D(10), D(9), D(-1))
    assert [(mv.direction, mv.qty, mv.value) for mv in said.moves] == [
        (mv.direction, mv.qty, mv.value) for mv in plain.moves]
    assert [(ln.account_id, ln.debit, ln.credit) for ln in said.lines] == [
        (ln.account_id, ln.debit, ln.credit) for ln in plain.lines]
    said_card = approvals.propose(engine, REGISTRY.contracts["record_stock_count"], {"lines": [
        {"item": "Copper Wire", "warehouse": warehouse, "counted": "9", "unit": unit}]})
    assert said_card.card["books"] == ["5200 Stock Adjustment: debit 20.00 USD",
                                       "1300 Inventory: credit 20.00 USD"]


def test_count_then_cancel_restores_the_books(engine):
    warehouse = _stocked(engine)
    _commit(engine, "record_opening_stock", {"lines": [
        {"item": "Copper Wire", "warehouse": warehouse, "quantity": "10", "rate": "20.00"}]})
    counted = _commit(engine, "record_stock_count", {"lines": [
        {"item": "Copper Wire", "warehouse": warehouse, "counted": "9"}]})
    out = _commit(engine, "cancel_stock_movement",
                  {"document": counted.data["number"], "date": DAY})
    assert out.status == "committed", out.text
    with engine.connect() as conn:
        company_id = conn.execute(select(m.company.c.id)).scalar_one()
    assert tuple(_on_hand(engine, company_id, "Copper Wire", warehouse)) == (D(10), D("200.00"))


def _currency_books(engine, currency):
    return Books(engine, {"name": f"counts in {currency}", "books": {
        "currency": currency,
        "warehouses": {"@wh:main": {"name": "Main Store", "account": "@acct:inv"}},
        "items": {"@item:wire": {"method": "moving_average"}},
        "default_warehouse": "@wh:main",
    }, "before": []})


@pytest.mark.parametrize("currency,qty,rate,value", [("JPY", "12", "4", "4"),
                                                     ("KWD", "12", "4.251", "4.251")])
def test_count_and_write_off_money_in_yen_and_dinars(engine, currency, qty, rate, value):
    books = _currency_books(engine, currency)
    books.apply([{"op": "receive", "voucher": "@v:receipt", "item": "@item:wire",
                  "warehouse": "@wh:main", "qty": qty, "rate": rate, "date": DAY}])
    card = approvals.propose(engine, REGISTRY.contracts["record_stock_count"], {"lines": [
        {"item": "Wire", "warehouse": "Main Store", "counted": "11"}], "date": DAY},
        company_id=books.company)
    assert dict(card.card["lines"])["Wire"].endswith(f"value {value} {currency}; moving-average cost")
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out.text
    assert _ledger(engine, books.company, out.data["number"]) == [("1300", D(0), D(value)),
                                                                     ("5200", D(value), D(0))]
    card = approvals.propose(engine, REGISTRY.contracts["write_off_stock"],
                             {"item": "Wire", "quantity": "1", "date": DAY}, company_id=books.company)
    assert dict(card.card["lines"])["Stock cost"] == f"Moving average: {value} {currency}"
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out.text
    assert _ledger(engine, books.company, out.data["number"]) == [("1300", D(0), D(value)),
                                                                     ("5210", D(value), D(0))]


@pytest.mark.parametrize("currency,smallest", [("JPY", "1 JPY"), ("KWD", "0.001 KWD")])
def test_below_minor_unit_names_the_smallest_unit(engine, currency, smallest):
    books = _currency_books(engine, currency)
    tiny = "0.1" if currency == "JPY" else "0.0001"
    books.apply([{"op": "receive", "voucher": "@v:receipt", "item": "@item:wire",
                  "warehouse": "@wh:main", "qty": "10", "rate": tiny, "date": DAY}])
    with pytest.raises(Refusal) as exc:
        approvals.propose(engine, REGISTRY.contracts["record_stock_count"], {"lines": [
            {"item": "Wire", "warehouse": "Main Store", "counted": "11"}], "date": DAY},
            company_id=books.company)
    assert exc.value.code == "receipt_below_minor_unit"
    assert smallest in exc.value.message
