"""Stock value against the books: one line for each account, and the places of a shared account under it."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from erpclaw_core import ledger
from erpclaw_core.common import company_ctx, new_id
from stock_view_helpers import (amount_rows, company, extra_stock_account, figures_in_order, make_item,
                                make_supplier, make_warehouse, read_vs_books, receive)

DAY = "2026-10-20"


def _post_to_stock_account(engine, cid, amount):
    """An entry by hand on the stock account that no stock movement made: a gap that is true."""
    with engine.begin() as conn:
        ctx = company_ctx(conn, company_id=cid)
        ledger.lock_chain(ctx)
        ledger.post(ctx, date(2026, 10, 21), "journal", new_id(), [
            ledger.Line(ledger.account_by_number(ctx, "1300")["id"], debit=Decimal(amount)),
            ledger.Line(ledger.account_by_number(ctx, "1100")["id"], credit=Decimal(amount))])


def test_two_places_on_one_account_are_one_line_with_the_places_under_it(engine):
    cid = company(engine)
    make_warehouse(engine, cid, "Main Warehouse", default=True)
    make_warehouse(engine, cid, "Leeds")
    make_item(engine, cid, "Widget", rate="12.00", method="fifo")
    make_supplier(engine, cid, "Elm Bearing Foundry")
    receive(engine, cid, "Elm Bearing Foundry", [{"item": "Widget", "quantity": "100", "rate": "12.00"}],
            DAY, warehouse="Main Warehouse")
    receive(engine, cid, "Elm Bearing Foundry", [{"item": "Widget", "quantity": "30", "rate": "12.00"}],
            DAY, warehouse="Leeds")
    out = read_vs_books(engine, cid)
    assert out.data == {"count": 2}
    assert amount_rows(out.amounts) == [
        ("ledger", "1300 Inventory", "1560.00"),
        ("stock_value", "1300 Inventory", "1560.00"),
        ("gap", "1300 Inventory", "0.00"),
        ("stock_value", "Main Warehouse", "1200.00"),
        ("stock_value", "Leeds", "360.00")]
    assert out.text.splitlines() == [
        "1300 Inventory: ledger 1,560.00, stock value 1,560.00, gap 0.00",
        "Main Warehouse 1,200.00",
        "Leeds 360.00"]
    assert figures_in_order(out.text, out.amounts, "USD")


def test_a_true_gap_on_a_shared_account_shows_once(engine):
    cid = company(engine)
    make_warehouse(engine, cid, "Main Warehouse", default=True)
    make_warehouse(engine, cid, "Leeds")
    make_item(engine, cid, "Widget", rate="12.00", method="fifo")
    make_supplier(engine, cid, "Elm Bearing Foundry")
    receive(engine, cid, "Elm Bearing Foundry", [{"item": "Widget", "quantity": "10", "rate": "12.00"}],
            DAY, warehouse="Main Warehouse")
    receive(engine, cid, "Elm Bearing Foundry", [{"item": "Widget", "quantity": "5", "rate": "12.00"}],
            DAY, warehouse="Leeds")
    _post_to_stock_account(engine, cid, "7.50")
    out = read_vs_books(engine, cid)
    assert amount_rows(out.amounts) == [
        ("ledger", "1300 Inventory", "187.50"),
        ("stock_value", "1300 Inventory", "180.00"),
        ("gap", "1300 Inventory", "7.50"),
        ("stock_value", "Main Warehouse", "120.00"),
        ("stock_value", "Leeds", "60.00")]
    assert out.text.splitlines()[0] == "1300 Inventory: ledger 187.50, stock value 180.00, gap 7.50"
    assert figures_in_order(out.text, out.amounts, "USD")


def test_one_place_on_its_account_keeps_its_line_and_its_names(engine):
    cid = company(engine)
    make_warehouse(engine, cid, "Main Warehouse", default=True)
    make_item(engine, cid, "Widget", rate="12.00", method="fifo")
    make_supplier(engine, cid, "Elm Bearing Foundry")
    receive(engine, cid, "Elm Bearing Foundry", [{"item": "Widget", "quantity": "10", "rate": "12.00"}],
            DAY, warehouse="Main Warehouse")
    _post_to_stock_account(engine, cid, "2.00")
    out = read_vs_books(engine, cid)
    assert out.data == {"count": 1}
    assert amount_rows(out.amounts) == [
        ("ledger", "Main Warehouse", "122.00"),
        ("stock_value", "Main Warehouse", "120.00"),
        ("gap", "Main Warehouse", "2.00")]
    assert out.text.splitlines() == [
        "Main Warehouse: ledger 122.00 USD, stock value 120.00 USD, gap 2.00 USD"]
    assert figures_in_order(out.text, out.amounts, "USD")


def test_two_accounts_with_no_gap_have_no_shared_line(engine):
    cid = company(engine)
    make_warehouse(engine, cid, "Main Warehouse", default=True)
    leeds_account = extra_stock_account(engine, cid, "1301", "Inventory - Leeds")
    make_warehouse(engine, cid, "Leeds", account=leeds_account)
    make_item(engine, cid, "Widget", rate="12.00", method="fifo")
    make_supplier(engine, cid, "Elm Bearing Foundry")
    receive(engine, cid, "Elm Bearing Foundry", [{"item": "Widget", "quantity": "100", "rate": "12.00"}],
            DAY, warehouse="Main Warehouse")
    receive(engine, cid, "Elm Bearing Foundry", [{"item": "Widget", "quantity": "30", "rate": "12.00"}],
            DAY, warehouse="Leeds")
    out = read_vs_books(engine, cid)
    assert out.data == {"count": 2}
    assert amount_rows(out.amounts) == [
        ("ledger", "Main Warehouse", "1200.00"),
        ("stock_value", "Main Warehouse", "1200.00"),
        ("gap", "Main Warehouse", "0.00"),
        ("ledger", "Leeds", "360.00"),
        ("stock_value", "Leeds", "360.00"),
        ("gap", "Leeds", "0.00")]
    assert out.text.splitlines() == [
        "Main Warehouse: ledger 1,200.00 USD, stock value 1,200.00 USD, gap 0.00 USD",
        "Leeds: ledger 360.00 USD, stock value 360.00 USD, gap 0.00 USD"]
    assert figures_in_order(out.text, out.amounts, "USD")


def test_a_warehouse_with_no_stock_values_nothing(engine):
    cid = company(engine)
    make_warehouse(engine, cid, "Main Warehouse", default=True)
    make_warehouse(engine, cid, "Leeds")
    make_item(engine, cid, "Widget", rate="12.00", method="fifo")
    make_supplier(engine, cid, "Elm Bearing Foundry")
    receive(engine, cid, "Elm Bearing Foundry", [{"item": "Widget", "quantity": "100", "rate": "12.00"}],
            DAY, warehouse="Main Warehouse")
    out = read_vs_books(engine, cid)
    assert out.data == {"count": 2}
    assert amount_rows(out.amounts) == [
        ("ledger", "1300 Inventory", "1200.00"),
        ("stock_value", "1300 Inventory", "1200.00"),
        ("gap", "1300 Inventory", "0.00"),
        ("stock_value", "Main Warehouse", "1200.00"),
        ("stock_value", "Leeds", "0.00")]
    assert figures_in_order(out.text, out.amounts, "USD")


def test_no_warehouses_gives_an_empty_answer(engine):
    out = read_vs_books(engine, company(engine))
    assert out.data == {"count": 0}
    assert out.amounts == []
    assert out.text == "No warehouses."
