"""Stock value against the books: one row for each warehouse, and the shared-account line."""
from __future__ import annotations

from stock_view_helpers import (amount_rows, company, extra_stock_account, figures_in_order, make_item,
                                make_supplier, make_warehouse, read_vs_books, receive)

DAY = "2026-10-20"


def test_shared_account_shows_its_balance_against_each_warehouse(engine):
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
        ("ledger", "Main Warehouse", "1560.00"),
        ("stock_value", "Main Warehouse", "1200.00"),
        ("gap", "Main Warehouse", "360.00"),
        ("ledger", "Leeds", "1560.00"),
        ("stock_value", "Leeds", "360.00"),
        ("gap", "Leeds", "1200.00")]
    assert out.text.splitlines() == [
        "Main Warehouse: ledger 1,560.00 USD, stock value 1,200.00 USD, gap 360.00 USD",
        "Leeds: ledger 1,560.00 USD, stock value 360.00 USD, gap 1,200.00 USD",
        "Account 1300 Inventory (Main Warehouse, Leeds): ledger 1,560.00 USD, stock value 1,560.00 USD, "
        "gap 0.00 USD"]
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
        ("ledger", "Main Warehouse", "1200.00"),
        ("stock_value", "Main Warehouse", "1200.00"),
        ("gap", "Main Warehouse", "0.00"),
        ("ledger", "Leeds", "1200.00"),
        ("stock_value", "Leeds", "0.00"),
        ("gap", "Leeds", "1200.00")]
    assert figures_in_order(out.text, out.amounts, "USD")


def test_no_warehouses_gives_an_empty_answer(engine):
    out = read_vs_books(engine, company(engine))
    assert out.data == {"count": 0}
    assert out.amounts == []
    assert out.text == "No warehouses."
