"""The stock views in yen and Kuwaiti dinars: money at the books' scale, quantities exact."""
from __future__ import annotations

import pytest

from erpclaw_core.common import company_ctx, new_id
from conftest import file_books

from erpclaw_core.setup import create_company
from stock_view_helpers import (amount_rows, figures_in_order, make_item, make_supplier, make_warehouse,
                                read_list_stock, read_vs_books, receive)

DAY = "2026-10-20"


@pytest.fixture(params=["JPY", "KWD"])
def cid(request, engine):
    engine = file_books(engine)
    return create_company(engine, f"Currency views {new_id()[:8]}", request.param)


def test_list_stock_money_at_scale(cid, engine):
    with engine.connect() as conn:
        ctx = company_ctx(conn, company_id=cid)
        currency = ctx.currency
    rate = "4" if currency == "JPY" else "4.25"
    make_warehouse(engine, cid, "Main Warehouse", default=True)
    make_item(engine, cid, "Copper Wire", rate="1", unit="each", method="moving_average")
    make_supplier(engine, cid, "Elm Bearing Foundry")
    receive(engine, cid, "Elm Bearing Foundry",
            [{"item": "Copper Wire", "quantity": "12.5", "rate": rate}], DAY, warehouse="Main Warehouse")
    out = read_list_stock(engine, cid)
    value = "50" if currency == "JPY" else "53.125"
    cost = "4" if currency == "JPY" else "4.250"
    assert out.data == {"count": 1, "page": 1}
    assert amount_rows(out.amounts) == [
        ("on_hand", "Copper Wire @ Main Warehouse", "12.5"),
        ("reserved", "Copper Wire @ Main Warehouse", "0"),
        ("available", "Copper Wire @ Main Warehouse", "12.5"),
        ("value", "Copper Wire @ Main Warehouse", value),
        ("on_hand", "TOTAL", "12.5"),
        ("value", "TOTAL", value),
        ("average_cost", "TOTAL", cost)]
    assert out.text.splitlines() == [
        f"Copper Wire @ Main Warehouse: 12.5 each on hand, 0 reserved, 12.5 available, {value} {currency}",
        f"TOTAL: 12.5 each on hand, {value} {currency}. Cost of one on average: {cost}"]
    assert figures_in_order(out.text, out.amounts, currency)


def test_vs_books_money_at_scale(cid, engine):
    with engine.connect() as conn:
        currency = company_ctx(conn, company_id=cid).currency
    rate = "4" if currency == "JPY" else "4.25"
    make_warehouse(engine, cid, "Main Warehouse", default=True)
    make_item(engine, cid, "Copper Wire", rate="1", unit="each", method="moving_average")
    make_supplier(engine, cid, "Elm Bearing Foundry")
    receive(engine, cid, "Elm Bearing Foundry",
            [{"item": "Copper Wire", "quantity": "12.5", "rate": rate}], DAY, warehouse="Main Warehouse")
    out = read_vs_books(engine, cid)
    value = "50" if currency == "JPY" else "53.125"
    zero = "0" if currency == "JPY" else "0.000"
    assert out.data == {"count": 1}
    assert amount_rows(out.amounts) == [
        ("ledger", "Main Warehouse", value),
        ("stock_value", "Main Warehouse", value),
        ("gap", "Main Warehouse", zero)]
    assert out.text == (f"Main Warehouse: ledger {value} {currency}, stock value {value} {currency}, "
                        f"gap {zero} {currency}")
    assert figures_in_order(out.text, out.amounts, currency)
