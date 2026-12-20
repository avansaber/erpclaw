"""The bin tables' keys and checks refuse, through the books' own constraints.

Each refusal below is the database's: a duplicate key, a dangling reference or a value outside its
check. A bin code repeats across warehouses but never inside one; a bin quantity is canonical and
never below zero; a barcode names exactly one of an item and a bin.
"""
from __future__ import annotations

import sys
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy.exc import DBAPIError
from conftest import file_books


TESTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TESTS / "stock"))

import stock_fixtures as sf
from erpclaw_core.common import new_id
from erpclaw_stock import tables as t

DAY = date(2026, 5, 4)
AT = datetime(2026, 5, 4, 12, 0, tzinfo=timezone.utc)

CASE = {"name": "bin tables", "books": {
    "currency": "USD",
    "warehouses": {"@wh:main": {"name": "Main Store", "account": "@acct:inv"},
                   "@wh:back": {"name": "Back Store", "account": "@acct:inv"}},
    "items": {"@item:wire": {"method": "moving_average"}, "@item:bolt": {"method": "fifo"}},
    "default_warehouse": "@wh:main",
}, "before": []}


@pytest.fixture
def books(engine):
    engine = file_books(engine)
    return sf.Books(engine, CASE)


def refused(conn, statement, match: str) -> None:
    if match.startswith("uq_"):
        match = f"(?:{match}|UNIQUE constraint failed)"
    elif match.startswith("fk_"):
        match = f"(?:{match}|FOREIGN KEY constraint failed)"
    with pytest.raises(DBAPIError, match=match):
        with conn.begin_nested():
            conn.execute(statement)


def bin_row(books, code="A-01", warehouse="@wh:main", **over):
    row = {"id": new_id(), "company_id": books.company, "warehouse_id": books.sym(warehouse),
           "code": code, "kind": "bin", "active": True, "created_at": AT}
    row.update(over)
    return row


def test_bin_code_unique_in_a_warehouse_and_blank_refused(books):
    with books.engine.begin() as conn:
        conn.execute(t.bin.insert().values(**bin_row(books)))
        refused(conn, t.bin.insert().values(**bin_row(books)), "uq_stock_bin_code")
        conn.execute(t.bin.insert().values(
            **bin_row(books, warehouse="@wh:back")))  # the same code, another warehouse
        refused(conn, t.bin.insert().values(**bin_row(books, code="")), "ck_stock_bin_code")
        refused(conn, t.bin.insert().values(
            **{**bin_row(books, code="A-02"), "warehouse_id": new_id()}), "fk_stock_bin_warehouse")


def test_bin_kinds_and_server_defaults(books):
    with books.engine.begin() as conn:
        for n, kind in enumerate(("bin", "shelf", "rack", "cold_room", "stage", "quarantine")):
            conn.execute(t.bin.insert().values(**bin_row(books, code=f"K-{n}", kind=kind)))
        refused(conn, t.bin.insert().values(**bin_row(books, code="K-x", kind="drawer")),
                "ck_stock_bin_kind")
        bare = {"id": new_id(), "company_id": books.company, "warehouse_id": books.sym("@wh:main"),
                "code": "D-01", "created_at": AT}
        row = conn.execute(t.bin.insert().values(**bare).returning(
            t.bin.c.kind, t.bin.c.active)).one()
        assert (row.kind, row.active) == ("bin", True)


def stock_row(books, bin_id, item="@item:wire", qty="40"):
    return {"id": new_id(), "company_id": books.company, "bin_id": bin_id,
            "item_id": books.sym(item), "qty": qty}


def test_bin_stock_pair_and_quantity(books):
    with books.engine.begin() as conn:
        made = bin_row(books)
        other = bin_row(books, code="A-02")
        conn.execute(t.bin.insert().values(**made))
        conn.execute(t.bin.insert().values(**other))
        conn.execute(t.bin_stock.insert().values(**stock_row(books, made["id"])))
        refused(conn, t.bin_stock.insert().values(**stock_row(books, made["id"])),
                "uq_stock_bin_stock_pair")
        conn.execute(t.bin_stock.insert().values(  # the same item, another bin
            **stock_row(books, other["id"])))
        conn.execute(t.bin_stock.insert().values(  # nothing left still has its row
            **stock_row(books, made["id"], item="@item:bolt", qty="0")))
        refused(conn, t.bin_stock.insert().values(
            **stock_row(books, made["id"], item="@item:bolt", qty="-1")), "ck_stock_bin_stock_qty")
        refused(conn, t.bin_stock.insert().values(
            **stock_row(books, made["id"], item="@item:bolt", qty="1.00001")),
                "ck_stock_bin_stock_qty")
        refused(conn, t.bin_stock.insert().values(
            **stock_row(books, new_id())), "fk_stock_bin_stock_bin")
        refused(conn, t.bin_stock.insert().values(
            **{**stock_row(books, made["id"]), "item_id": new_id()}), "fk_stock_bin_stock_item")


def voucher_row(books, number="V-1", kind="count"):
    return {"id": new_id(), "company_id": books.company, "kind": kind, "number": number,
            "posting_date": DAY, "created_at": AT}


def line_row(books, voucher, line_no=1, item="@item:wire"):
    return {"id": new_id(), "company_id": books.company, "voucher_id": voucher, "line_no": line_no,
            "item_id": books.sym(item), "warehouse_id": books.sym("@wh:main"), "currency": "USD",
            "qty_moved": "1", "direction": "in", "value": Decimal("1.00")}


def test_voucher_line_bin_key(books):
    with books.engine.begin() as conn:
        made = bin_row(books)
        conn.execute(t.bin.insert().values(**made))
        voucher = voucher_row(books)
        conn.execute(t.voucher.insert().values(**voucher))
        conn.execute(t.voucher_line.insert().values(
            **{**line_row(books, voucher["id"]), "bin_id": made["id"]}))
        conn.execute(t.voucher_line.insert().values(  # a line with no bin still inserts
            line_row(books, voucher["id"], line_no=2, item="@item:bolt")))
        spare = voucher_row(books, number="V-2")
        conn.execute(t.voucher.insert().values(**spare))
        refused(conn, t.voucher_line.insert().values(
            **{**line_row(books, spare["id"]), "bin_id": new_id()}),
                "fk_stock_voucher_line_bin")


def barcode_row(books, code="WIDGET-1", **over):
    row = {"id": new_id(), "company_id": books.company, "code": code, "kind": "plain",
           "item_id": books.sym("@item:wire"), "created_at": AT, "bin_id": None}
    row.update(over)
    return row


def test_barcode_names_exactly_one_of_item_and_bin(books):
    with books.engine.begin() as conn:
        made = bin_row(books)
        conn.execute(t.bin.insert().values(**made))
        conn.execute(t.barcode.insert().values(**barcode_row(books)))  # an item row, as before
        conn.execute(t.barcode.insert().values(  # a bin row, with no item
            **barcode_row(books, "BIN-A-01", item_id=None, bin_id=made["id"])))
        refused(conn, t.barcode.insert().values(
            **barcode_row(books, "BOTH-1", bin_id=made["id"])), "ck_stock_barcode_target")
        refused(conn, t.barcode.insert().values(
            **barcode_row(books, "NONE-1", item_id=None)), "ck_stock_barcode_target")
        refused(conn, t.barcode.insert().values(
            **barcode_row(books, "BIN-X", item_id=None, bin_id=new_id())), "fk_stock_barcode_bin")


def uniques(table) -> set:
    from sqlalchemy import UniqueConstraint

    return {tuple(c.name for c in u.columns) for u in table.constraints if isinstance(u, UniqueConstraint)}


def test_new_table_policies_uniques_and_company_keys():
    assert [table.name for table in t.TABLES[24:26]] == ["stock_bin", "stock_bin_stock"]
    assert t.bin.info["owner"] == "stock" and t.bin_stock.info["owner"] == "stock"
    assert t.bin.info["runtime"].insert and not t.bin.info["runtime"].delete
    assert t.bin.info["runtime"].update == ("code", "active")
    assert t.bin_stock.info["runtime"].insert and not t.bin_stock.info["runtime"].delete
    assert t.bin_stock.info["runtime"].update == ("qty",)
    for table in (t.bin, t.bin_stock):
        assert ("company_id", "id") in uniques(table), table.name
        references = [tuple(f.parent.name for f in fk.elements)
                      for fk in table.foreign_key_constraints if len(fk.elements) > 1]
        assert references and all(columns[0] == "company_id" for columns in references), table.name
    assert uniques(t.bin) >= {("warehouse_id", "code")}
    assert uniques(t.bin_stock) >= {("bin_id", "item_id")}
