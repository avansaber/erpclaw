"""The new stock tables' keys and checks refuse, through the books' own constraints.

Each refusal below is the database's: a duplicate key, a dangling reference or a value outside its check.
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

CASE = {"name": "stock tables", "books": {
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


def lot_row(books, number="LOT-1", item="@item:wire"):
    return {"id": new_id(), "company_id": books.company, "item_id": books.sym(item), "number": number,
            "created_at": AT}


def entry_row(books, seq=1, **over):
    row = {"id": new_id(), "company_id": books.company, "item_id": books.sym("@item:wire"),
           "warehouse_id": books.sym("@wh:main"), "currency": "USD", "posting_date": DAY, "seq": seq,
           "direction": "in", "qty": "10", "value": Decimal("10.00"), "qty_after": "10",
           "value_after": Decimal("10.00"), "voucher_type": "stock_receipt", "voucher_id": f"v-{seq}",
           "line_no": 1, "created_at": AT}
    row.update(over)
    return row


def voucher_row(books, number="V-1", kind="count"):
    return {"id": new_id(), "company_id": books.company, "kind": kind, "number": number, "posting_date": DAY,
            "created_at": AT}


def line_row(books, voucher, line_no=1, item="@item:wire"):
    return {"id": new_id(), "company_id": books.company, "voucher_id": voucher, "line_no": line_no,
            "item_id": books.sym(item), "warehouse_id": books.sym("@wh:main"), "currency": "USD", "qty_moved": "1",
            "direction": "in", "value": Decimal("1.00")}


def test_lot_and_serial_keys(books):
    with books.engine.begin() as conn:
        conn.execute(t.lot.insert().values(**lot_row(books)))
        refused(conn, t.lot.insert().values(**lot_row(books)), "uq_stock_lot_number")
        conn.execute(t.lot.insert().values(**lot_row(books, item="@item:bolt")))  # the same number, another item
        refused(conn, t.lot.insert().values(**lot_row(books, number="")), "ck_stock_lot_number")
        refused(conn, t.lot.insert().values(**{**lot_row(books, number="LOT-9"), "item_id": new_id()}),
                "fk_stock_lot_item")
        serial = {"id": new_id(), "company_id": books.company, "item_id": books.sym("@item:wire"),
                  "number": "S-1", "created_at": AT}
        conn.execute(t.serial.insert().values(**serial))
        refused(conn, t.serial.insert().values(**{**serial, "id": new_id()}), "uq_stock_serial_number")
        conn.execute(t.serial.insert().values(
            **{**serial, "id": new_id(), "item_id": books.sym("@item:bolt")}))
        refused(conn, t.serial.insert().values(**{**serial, "id": new_id(), "number": ""}),
                "ck_stock_serial_number")


def test_entry_serial_unit_and_lot(books):
    with books.engine.begin() as conn:
        lot = lot_row(books)
        conn.execute(t.lot.insert().values(**lot))
        serial = {"id": new_id(), "company_id": books.company, "item_id": books.sym("@item:wire"),
                  "number": "S-1", "created_at": AT}
        conn.execute(t.serial.insert().values(**serial))
        refused(conn, t.entry.insert().values(**entry_row(books, seq=1, serial_id=serial["id"], qty="2")),
                "ck_stock_entry_serial")
        conn.execute(t.entry.insert().values(**entry_row(books, seq=1, serial_id=serial["id"], qty="1")))
        refused(conn, t.entry.insert().values(**entry_row(books, seq=2, unit="box")), "ck_stock_entry_unit")
        refused(conn, t.entry.insert().values(**entry_row(books, seq=2, unit_qty="10")), "ck_stock_entry_unit")
        conn.execute(t.entry.insert().values(**entry_row(books, seq=2, unit="box", unit_qty="10")))
        refused(conn, t.entry.insert().values(**entry_row(books, seq=3, unit="box", unit_qty="10.00001")),
                "ck_stock_entry_unit_qty")
        conn.execute(t.entry.insert().values(**entry_row(books, seq=3, lot_id=lot["id"])))
        refused(conn, t.entry.insert().values(**entry_row(books, seq=4, lot_id=new_id())), "fk_stock_entry_lot")
        refused(conn, t.entry.insert().values(**entry_row(books, seq=4, serial_id=new_id(), qty="1")),
                "fk_stock_entry_serial")


def test_layer_lot(books):
    with books.engine.begin() as conn:
        lot = lot_row(books)
        conn.execute(t.lot.insert().values(**lot))
        first = entry_row(books, seq=1)
        second = entry_row(books, seq=2)
        conn.execute(t.entry.insert().values(**first))
        conn.execute(t.entry.insert().values(**second))
        layer = {"id": new_id(), "company_id": books.company, "entry_id": first["id"],
                 "item_id": books.sym("@item:wire"), "warehouse_id": books.sym("@wh:main"), "currency": "USD",
                 "qty": "10", "value": Decimal("10.00"), "lot_id": lot["id"]}
        conn.execute(t.layer.insert().values(**{**layer, "group_id": layer["id"]}))
        refused(conn, t.layer.insert().values(
            **{**layer, "id": new_id(), "entry_id": second["id"], "group_id": layer["id"],
               "lot_id": new_id()}), "fk_stock_layer_lot")


def test_voucher_move_kind_and_plan_link(books):
    with books.engine.begin() as conn:
        plan = {"id": new_id(), "company_id": books.company, "number": "CP-1",
                "warehouse_id": books.sym("@wh:main"), "plan_date": DAY, "created_at": AT}
        conn.execute(t.count_plan.insert().values(**plan))
        first = voucher_row(books, number="V-1", kind="move")
        conn.execute(t.voucher.insert().values(**first))
        refused(conn, t.voucher.insert().values(**voucher_row(books, number="V-2", kind="bogus")),
                "ck_stock_voucher_kind")
        conn.execute(t.voucher.insert().values(
            **{**voucher_row(books, number="V-2", kind="count"), "count_plan_id": plan["id"]}))
        refused(conn, t.voucher.insert().values(
            **{**voucher_row(books, number="V-3", kind="count"), "count_plan_id": plan["id"]}),
                "uq_stock_voucher_count_plan")
        refused(conn, t.voucher.insert().values(
            **{**voucher_row(books, number="V-4", kind="count"), "count_plan_id": new_id()}),
                "fk_stock_voucher_count_plan")


def test_voucher_line_lot_key(books):
    with books.engine.begin() as conn:
        lot = lot_row(books)
        other = lot_row(books, number="LOT-2")
        conn.execute(t.lot.insert().values(**lot))
        conn.execute(t.lot.insert().values(**other))
        voucher = voucher_row(books)
        conn.execute(t.voucher.insert().values(**voucher))
        conn.execute(t.voucher_line.insert().values(**{**line_row(books, voucher["id"]), "lot_id": lot["id"]}))
        refused(conn, t.voucher_line.insert().values(
            **{**line_row(books, voucher["id"], line_no=2), "lot_id": lot["id"]}), "uq_stock_voucher_line_pair")
        conn.execute(t.voucher_line.insert().values(
            **{**line_row(books, voucher["id"], line_no=2), "lot_id": other["id"]}))
        refused(conn, t.voucher_line.insert().values(
            **{**line_row(books, voucher["id"], line_no=3), "lot_id": new_id()}), "fk_stock_voucher_line_lot")
        plain = voucher_row(books, number="V-2")
        conn.execute(t.voucher.insert().values(**plain))
        conn.execute(t.voucher_line.insert().values(**line_row(books, plain["id"])))
        refused(conn, t.voucher_line.insert().values(**line_row(books, plain["id"], line_no=2)),
                "uq_stock_voucher_line_pair")


def test_move_request_and_request_lines(books):
    main, back = books.sym("@wh:main"), books.sym("@wh:back")
    with books.engine.begin() as conn:
        request = {"id": new_id(), "company_id": books.company, "number": "REQ-1", "request_date": DAY,
                   "source_warehouse_id": main, "target_warehouse_id": back, "created_at": AT}
        conn.execute(t.request.insert().values(**request))
        refused(conn, t.request.insert().values(**{**request, "id": new_id()}), "uq_stock_request_number")
        refused(conn, t.request.insert().values(
            **{**request, "id": new_id(), "number": "REQ-2", "target_warehouse_id": main}),
                "ck_stock_request_warehouses")
        item = {"id": new_id(), "company_id": books.company, "request_id": request["id"], "line_no": 1,
                "item_id": books.sym("@item:wire"), "qty": "5"}
        conn.execute(t.request_line.insert().values(**item))
        refused(conn, t.request_line.insert().values(**{**item, "id": new_id()}), "uq_stock_request_line_number")
        refused(conn, t.request_line.insert().values(**{**item, "id": new_id(), "line_no": 2}),
                "uq_stock_request_line_item")
        refused(conn, t.request_line.insert().values(
            **{**item, "id": new_id(), "line_no": 0, "item_id": books.sym("@item:bolt")}),
                "ck_stock_request_line_number")
        refused(conn, t.request_line.insert().values(
            **{**item, "id": new_id(), "line_no": 3, "item_id": books.sym("@item:bolt"), "qty": "0"}),
                "ck_stock_request_line_qty_positive")
        voucher = voucher_row(books, kind="move")
        spare = voucher_row(books, number="V-9", kind="move")
        conn.execute(t.voucher.insert().values(**voucher))
        conn.execute(t.voucher.insert().values(**spare))
        move = {"id": new_id(), "company_id": books.company, "voucher_id": voucher["id"],
                "source_warehouse_id": main, "target_warehouse_id": back, "request_id": request["id"]}
        conn.execute(t.move.insert().values(**move))
        refused(conn, t.move.insert().values(**{**move, "id": new_id()}), "uq_stock_move_voucher")
        refused(conn, t.move.insert().values(
            **{**move, "id": new_id(), "voucher_id": spare["id"], "request_id": None,
               "target_warehouse_id": main}), "ck_stock_move_warehouses")
        refused(conn, t.move.insert().values(
            **{**move, "id": new_id(), "voucher_id": spare["id"], "request_id": new_id()}),
                "fk_stock_move_request")


def test_count_plan_and_lines(books):
    with books.engine.begin() as conn:
        lot = lot_row(books)
        conn.execute(t.lot.insert().values(**lot))
        plan = {"id": new_id(), "company_id": books.company, "number": "CP-1",
                "warehouse_id": books.sym("@wh:main"), "plan_date": DAY, "created_at": AT}
        conn.execute(t.count_plan.insert().values(**plan))
        refused(conn, t.count_plan.insert().values(**{**plan, "id": new_id()}), "uq_stock_count_plan_number")
        frozen = {"id": new_id(), "company_id": books.company, "plan_id": plan["id"], "line_no": 1,
                  "item_id": books.sym("@item:wire"), "currency": "USD", "expected_qty": "10",
                  "expected_value": Decimal("10.00"), "head_seq": 3}
        conn.execute(t.count_line.insert().values(**frozen))
        refused(conn, t.count_line.insert().values(**{**frozen, "id": new_id()}), "uq_stock_count_line_number")
        refused(conn, t.count_line.insert().values(**{**frozen, "id": new_id(), "line_no": 2}),
                "uq_stock_count_line_item")
        conn.execute(t.count_line.insert().values(**{**frozen, "id": new_id(), "line_no": 2, "lot_id": lot["id"]}))
        refused(conn, t.count_line.insert().values(
            **{**frozen, "id": new_id(), "line_no": 0, "item_id": books.sym("@item:bolt")}),
                "ck_stock_count_line_number")
        refused(conn, t.count_line.insert().values(**{**frozen, "id": new_id(), "line_no": 3,
                                                       "item_id": books.sym("@item:bolt"), "head_seq": 0}),
                "ck_stock_count_line_head_seq")
        refused(conn, t.count_line.insert().values(**{**frozen, "id": new_id(), "line_no": 3,
                                                       "item_id": books.sym("@item:bolt"), "expected_qty": "0"}),
                "ck_stock_count_line_expected_qty_positive")
        refused(conn, t.count_line.insert().values(**{**frozen, "id": new_id(), "line_no": 3,
                                                       "item_id": books.sym("@item:bolt"),
                                                       "expected_value": Decimal("10.0")}),
                "ck_stock_count_line_expected_value_scale")
        refused(conn, t.count_line.insert().values(**{**frozen, "id": new_id(), "line_no": 3,
                                                       "item_id": books.sym("@item:bolt"), "lot_id": new_id()}),
                "fk_stock_count_line_lot")


def test_barcode_kinds_and_uniqueness(books):
    with books.engine.begin() as conn:
        for n, kind in enumerate(("EAN-13", "EAN-8", "UPC-A", "CODE-39", "plain")):
            conn.execute(t.barcode.insert().values(
                id=new_id(), company_id=books.company, code=f"code-{n}", kind=kind,
                item_id=books.sym("@item:wire"), created_at=AT))
        refused(conn, t.barcode.insert().values(
            id=new_id(), company_id=books.company, code="code-0", kind="plain",
            item_id=books.sym("@item:bolt"), created_at=AT), "uq_stock_barcode_code")
        refused(conn, t.barcode.insert().values(
            id=new_id(), company_id=books.company, code="code-x", kind="QR",
            item_id=books.sym("@item:wire"), created_at=AT), "ck_stock_barcode_kind")


def test_category_tree_and_links(books):
    with books.engine.begin() as conn:
        root = {"id": new_id(), "company_id": books.company, "name": "Copper", "parent_id": None,
                "created_at": AT}
        conn.execute(t.category.insert().values(**root))
        refused(conn, t.category.insert().values(**{**root, "id": new_id()}), "uq_stock_category_name")
        child = {"id": new_id(), "company_id": books.company, "name": "Wire", "parent_id": root["id"],
                 "created_at": AT}
        conn.execute(t.category.insert().values(**child))
        refused(conn, t.category.insert().values(**{**child, "id": new_id()}), "uq_stock_category_name")
        sibling = {"id": new_id(), "company_id": books.company, "name": "Copper", "parent_id": root["id"],
                   "created_at": AT}
        conn.execute(t.category.insert().values(**sibling))  # the same name under another parent
        refused(conn, t.category.insert().values(**{**sibling, "id": new_id(), "parent_id": new_id()}),
                "fk_stock_category_parent")
        link = {"id": new_id(), "company_id": books.company, "category_id": child["id"],
                "item_id": books.sym("@item:wire")}
        conn.execute(t.category_item.insert().values(**link))
        refused(conn, t.category_item.insert().values(**{**link, "id": new_id()}), "uq_stock_category_item_pair")
        refused(conn, t.category_item.insert().values(
            **{**link, "id": new_id(), "category_id": new_id()}), "fk_stock_category_item_category")


def uniques(table) -> set:
    from sqlalchemy import UniqueConstraint

    return {tuple(c.name for c in u.columns) for u in table.constraints if isinstance(u, UniqueConstraint)}


def test_new_table_policies_uniques_and_company_keys():
    assert {table.name for table in t.TABLES[9:24]} == {
        "stock_lot", "stock_serial", "stock_request", "stock_request_line", "stock_move", "stock_count_plan",
        "stock_count_line", "stock_barcode", "stock_category", "stock_category_item",
        "stock_reservation", "stock_reservation_use", "stock_reservation_release",
        "stock_landed_cost", "stock_landed_cost_line"}
    for table in t.TABLES[9:24]:
        assert table.info["owner"] == "stock", table.name
        policy = table.info["runtime"]
        assert policy.insert, table.name
        assert not policy.update, table.name
        assert policy.delete == (table is t.barcode), table.name
        assert ("company_id", "id") in uniques(table), table.name
        references = [tuple(f.parent.name for f in fk.elements)
                      for fk in table.foreign_key_constraints if len(fk.elements) > 1]
        assert references and all(columns[0] == "company_id" for columns in references), table.name
    assert uniques(t.lot) >= {("company_id", "item_id", "number")}
    assert uniques(t.serial) >= {("company_id", "item_id", "number")}
    assert uniques(t.request) >= {("company_id", "number")}
    assert uniques(t.request_line) >= {("request_id", "line_no"), ("request_id", "item_id")}
    assert uniques(t.move) >= {("company_id", "voucher_id")}
    assert uniques(t.count_plan) >= {("company_id", "number")}
    assert uniques(t.count_line) >= {("plan_id", "line_no"), ("plan_id", "item_id", "lot_id", "bin_id")}
    assert uniques(t.barcode) >= {("company_id", "code")}
    assert uniques(t.category) >= {("company_id", "parent_id", "name")}
    assert uniques(t.category_item) >= {("category_id", "item_id")}
