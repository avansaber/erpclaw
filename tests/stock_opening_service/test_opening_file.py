"""The opening stock file way: one line posts against the temporary opening account, many lines in one call, and
each refusal carries its row."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import approvals, ledger, models as m
from erpclaw_core.common import Refusal, company_ctx

import opening_caller as caller
import opening_setup as setup
from service_plugins import install
from conftest import file_books

from erpclaw_core.db import create_all



@pytest.fixture
def books(engine, monkeypatch):
    engine = file_books(engine)
    create_all(engine)
    cid = setup.fresh_company(engine)
    install(monkeypatch, engine, caller.plugin())
    setup.add_clearing(engine, cid)
    setup.stocked(engine, cid, ["Copper Wire"])
    return cid


def test_single_line_posts_inventory_against_temporary_opening(engine, books):
    out = setup.run_caller(engine, books, [{"item": "Copper Wire", "warehouse": "Main Warehouse",
                                            "quantity": "100", "rate": "15.00"}])
    assert out.status == "committed", out.text
    assert out.data["number"] == "OS-2026-00001"
    assert setup.voucher_posting_lines(engine, books, out.data["voucher_id"]) == [
        {"number": "1300", "name": "Inventory", "debit": "1500.00", "credit": "0.00"},
        {"number": "1910", "name": "Temporary Opening", "debit": "0.00", "credit": "1500.00"},
    ]
    assert setup.head_qty_value(engine, books, "Copper Wire", "Main Warehouse") == (Decimal("100"), Decimal("1500.00"))


def test_thirty_lines_in_one_call(engine, monkeypatch):
    cid = setup.fresh_company(engine)
    install(monkeypatch, engine, caller.plugin())
    setup.add_clearing(engine, cid)
    names = [f"Part-{i:02d}" for i in range(1, 31)]
    setup.stocked(engine, cid, names)
    lines = [{"item": name, "warehouse": "Main Warehouse", "quantity": "1", "rate": "10.00"} for name in names]
    out = setup.run_caller(engine, cid, lines)
    assert out.status == "committed", out.text
    assert out.data["total"] == "300.00"
    assert setup.voucher_posting_lines(engine, cid, out.data["voucher_id"]) == [
        {"number": "1300", "name": "Inventory", "debit": "300.00", "credit": "0.00"},
        {"number": "1910", "name": "Temporary Opening", "debit": "0.00", "credit": "300.00"},
    ]


def test_unknown_item_on_third_row_names_row_three(engine, books):
    with engine.begin() as conn:
        from erpclaw_core.masters import create_item
        from erpclaw_stock import service as stock

        ctx = company_ctx(conn, company_id=books)
        for name in ("Part-A", "Part-B"):
            stock.make_stock_item(ctx, create_item(ctx, name, Decimal("1")), "moving_average")
    lines = [{"item": "Part-A", "warehouse": "Main Warehouse", "quantity": "1", "rate": "1.00"},
             {"item": "Part-B", "warehouse": "Main Warehouse", "quantity": "1", "rate": "1.00"},
             {"item": "No Such Part", "warehouse": "Main Warehouse", "quantity": "1", "rate": "1.00"}]
    with pytest.raises(Refusal) as caught:
        setup.preview_lines(engine, books, lines)
    assert caught.value.code == "item_unknown"
    assert caught.value.data["line"] == 3


def test_bad_quantity_on_third_row_names_row_three(engine, books):
    with engine.begin() as conn:
        from erpclaw_core.masters import create_item
        from erpclaw_stock import service as stock

        ctx = company_ctx(conn, company_id=books)
        for name in ("Part-A", "Part-B"):
            stock.make_stock_item(ctx, create_item(ctx, name, Decimal("1")), "moving_average")
    lines = [{"item": "Part-A", "warehouse": "Main Warehouse", "quantity": "1", "rate": "1.00"},
             {"item": "Part-B", "warehouse": "Main Warehouse", "quantity": "1", "rate": "1.00"},
             {"item": "Copper Wire", "warehouse": "Main Warehouse", "quantity": "oops", "rate": "1.00"}]
    with pytest.raises(Refusal) as caught:
        setup.preview_lines(engine, books, lines)
    assert caught.value.code == "bad_quantity"
    assert caught.value.data["line"] == 3


def test_locked_start_refuses(engine, books):
    with engine.begin() as conn:
        ctx = company_ctx(conn, company_id=books)
        period = ledger.find_period(ctx, date(2026, 1, 1))
        ledger.set_period_status(ctx, period["id"], "locked")
    with pytest.raises(Refusal) as caught:
        setup.preview_lines(engine, books, [{"item": "Copper Wire", "warehouse": "Main Warehouse",
                                             "quantity": "1", "rate": "1.00"}])
    assert caught.value.code == "opening_period_closed"


def test_missing_temporary_opening_refuses(engine, monkeypatch):
    cid = setup.fresh_company(engine)
    install(monkeypatch, engine, caller.plugin())
    setup.stocked(engine, cid, ["Copper Wire"])
    with engine.begin() as conn:
        conn.execute(m.account.update().where(
            m.account.c.company_id == cid, m.account.c.number == "1910").values(account_type=None))
    with pytest.raises(Refusal) as caught:
        setup.preview_lines(engine, cid, [{"item": "Copper Wire", "warehouse": "Main Warehouse",
                                           "quantity": "1", "rate": "1.00"}])
    assert caught.value.code == "no_opening_clearing_account"


def test_preview_writes_nothing(engine, books):
    before = setup.counts(engine, books)
    out = setup.preview_lines(engine, books, [{"item": "Copper Wire", "warehouse": "Main Warehouse",
                                               "quantity": "100", "rate": "15.00"}])
    assert out["total"] == "1500.00"
    assert out["details"] == [{"item": "Copper Wire", "warehouse": "Main Warehouse", "quantity": "100",
                               "rate": "15", "value": "1500.00"}]
    assert out["lines"] == [
        {"account_number": "1300", "account_name": "Inventory", "debit": "1500.00", "credit": "0.00",
         "party": ""},
        {"account_number": "1910", "account_name": "Temporary Opening", "debit": "0.00",
         "credit": "1500.00", "party": ""},
    ]
    assert out["card_rows"] == [{"label": "Date", "value": "2026-01-01"},
                                {"label": "Total", "value": "1500.00 USD"}]
    assert setup.counts(engine, books) == before


def test_write_outside_a_card_refuses(engine, books):
    from erpclaw_core.plugins import call_service

    with engine.begin() as conn:
        with pytest.raises(Refusal) as caught:
            call_service(company_ctx(conn, company_id=books), "openingcaller", "stock.make_opening_stock",
                         {"lines": [{"item": "Copper Wire", "warehouse": "Main Warehouse", "quantity": "1",
                                     "rate": "1.00"}]})
    assert caught.value.code == "service_outside_commit"
