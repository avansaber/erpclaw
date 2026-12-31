"""Opening stock is taken again for an item in a place when each movement of that item there is undone; one
movement that stands refuses, and the refusal never sends a person to a count for an opening value."""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import text

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup

TODAY = "2026-10-01"


def make_books(monkeypatch, books_start):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    setup.create_own_books(eng)
    db.mark_demo(eng, db.EVAL_MARK)
    owner = door.person(eng)
    post(eng, owner, "set_up_company", {
        "name": "Opening Again Test Co", "currency": "USD", "fiscal_year_start_month": 1, "date_order": "MDY",
        "time_zone": "UTC", "books_start": books_start})
    post(eng, owner, "add_item", {"name": "Widget", "price": "100.00", "kind": "stock"})
    return eng, owner


@pytest.fixture
def books(monkeypatch):
    """New books that start today."""
    eng, owner = make_books(monkeypatch, TODAY)
    try:
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


@pytest.fixture
def older_books(monkeypatch):
    """New books that started a month ago: an undo of today is of a later day than the opening."""
    eng, owner = make_books(monkeypatch, "2026-09-01")
    try:
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def post(eng, owner, action, fields):
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def opening(quantity):
    return {"lines": [{"item": "Widget", "warehouse": "Main Warehouse", "quantity": quantity, "rate": "20.00"}]}


def undo_last_opening(eng, owner):
    with eng.connect() as conn:
        number = conn.execute(text("select number from stock_voucher where kind = 'opening' "
                                   "order by number desc")).scalars().first()
    post(eng, owner, "cancel_stock_movement", {"document": number})


def balances(eng):
    """Each account that holds a balance, by its number: debit less credit."""
    with eng.connect() as conn:
        rows = conn.execute(text(
            "select a.number, l.functional_debit, l.functional_credit from ledger_entry l "
            "join account a on a.id = l.account_id")).all()
    out: dict[str, Decimal] = {}
    for number, debit, credit in rows:
        out[number] = out.get(number, Decimal(0)) + Decimal(str(debit or 0)) - Decimal(str(credit or 0))
    return {number: str(value) for number, value in sorted(out.items()) if value}


def profit(eng, owner):
    got = door.act(eng, "get_report", {"report": "profit_and_loss"}, owner)
    assert got["kind"] == "read", got
    return Decimal(got["data"]["profit"])


def stock_account(eng):
    with eng.connect() as conn:
        return conn.execute(text("select a.number from stock_warehouse w join account a on a.id = w.account_id "
                                 "where w.name = 'Main Warehouse'")).scalar_one()


def test_an_opening_stock_typed_wrong_is_undone_and_entered_again(books):
    eng, owner = books
    # 1. Opening stock: 100 Widgets at 20.00, a typing error for 10. Undo it: all accounts are at 0.00
    post(eng, owner, "record_opening_stock", opening("100"))
    undo_last_opening(eng, owner)
    assert balances(eng) == {}
    # 2. Opening stock: 10 Widgets at 20.00 posts
    post(eng, owner, "record_opening_stock", opening("10"))
    # 3. profit 0.00, and 200.00 on 3900, as books that entered 10 the first time show
    assert profit(eng, owner) == Decimal("0.00")
    assert balances(eng) == {stock_account(eng): "200.00", "3900": "-200.00"}


def test_undo_then_the_same_opening_stock_again(older_books):
    eng, owner = older_books
    post(eng, owner, "record_opening_stock", opening("10"))
    undo_last_opening(eng, owner)
    post(eng, owner, "record_opening_stock", opening("10"))
    assert balances(eng) == {stock_account(eng): "200.00", "3900": "-200.00"}
    undo_last_opening(eng, owner)
    post(eng, owner, "record_opening_stock", opening("10"))
    assert profit(eng, owner) == Decimal("0.00")
    assert balances(eng) == {stock_account(eng): "200.00", "3900": "-200.00"}


def test_one_movement_that_stands_refuses_without_sending_to_a_count(books):
    eng, owner = books
    post(eng, owner, "add_supplier", {"name": "Supco"})
    post(eng, owner, "record_opening_stock", opening("100"))
    undo_last_opening(eng, owner)
    post(eng, owner, "record_goods_received", {"supplier": "Supco", "lines": [
        {"item": "Widget", "quantity": "5", "rate": "20.00"}]})
    got = door.act(eng, "record_opening_stock", opening("10"), owner)
    assert got["kind"] != "card" and got["code"] == "opening_stock_moved", got
    assert "count" not in got["text"], got
    assert got["text"] == ("Widget already has stock movements in Main Warehouse, so it can't take an opening "
                           "balance there. Once each of them is undone, the opening balance can be recorded.")


def test_an_opening_stock_with_an_earlier_write_off_both_undone_is_entered_again(older_books):
    eng, owner = older_books
    post(eng, owner, "record_opening_stock", opening("100"))
    post(eng, owner, "write_off_stock", {"item": "Widget", "quantity": "1", "reason": "broken",
                                         "date": "2026-09-15"})
    with eng.connect() as conn:
        write_off = conn.execute(text("select number from stock_voucher where kind = 'write_off'")).scalar_one()
    post(eng, owner, "cancel_stock_movement", {"document": write_off})
    undo_last_opening(eng, owner)
    assert balances(eng) == {}
    post(eng, owner, "record_opening_stock", opening("10"))
    assert profit(eng, owner) == Decimal("0.00")
    assert balances(eng) == {stock_account(eng): "200.00", "3900": "-200.00"}


def test_the_stock_export_of_a_day_before_the_undo_adds_up_both_opening_stocks(older_books):
    import csv
    import io
    import zipfile
    eng, owner = older_books
    post(eng, owner, "record_opening_stock", opening("100"))
    undo_last_opening(eng, owner)
    post(eng, owner, "record_opening_stock", opening("10"))

    def stock_csv(day):
        read = door.act(eng, "export_books", {"areas": ["stock"], "to_date": day}, owner)
        assert read["kind"] == "read", read
        with zipfile.ZipFile(db.data_root() / "exports" / read["data"]["path"]) as zf:
            rows = list(csv.DictReader(io.StringIO(zf.read("stock.csv").decode("utf-8"))))
        return [(r["warehouse"], r["item"], r["quantity"], r["value"]) for r in rows]

    # until the undo of today both opening stocks stand: the entries, the ledger and the export say 110, 2200.00
    with eng.connect() as conn:
        held = conn.execute(text(
            "select sum(case when direction = 'in' then 1 else -1 end * cast(qty as numeric)) "
            "from stock_ledger_entry where posting_date <= '2026-09-15'")).scalar_one()
    assert Decimal(str(held)) == 110
    assert balances_on(eng, "2026-09-15")[stock_account(eng)] == "2200.00"
    assert stock_csv("2026-09-15") == [("Main Warehouse", "Widget", "110", "2200.00")]
    assert stock_csv(TODAY) == [("Main Warehouse", "Widget", "10", "200.00")]


def balances_on(eng, day):
    """Each account that holds a balance on a day, by its number: every posting dated on it or before."""
    with eng.connect() as conn:
        rows = conn.execute(text(
            "select a.number, l.functional_debit, l.functional_credit from ledger_entry l "
            "join account a on a.id = l.account_id join posting p on p.id = l.posting_id "
            "where p.posting_date <= :day"), {"day": day}).all()
    out: dict[str, Decimal] = {}
    for number, debit, credit in rows:
        out[number] = out.get(number, Decimal(0)) + Decimal(str(debit or 0)) - Decimal(str(credit or 0))
    return {number: str(value) for number, value in sorted(out.items()) if value}
