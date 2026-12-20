"""The warehouse tables' keys and checks refuse, through the books' own constraints.

Each refusal below is the database's: a duplicate key, a dangling reference or a value outside its check.
Quantities are plain text, never money columns: a pick list and a package move no money.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError

from erpclaw_core import models as m
from erpclaw_core.common import new_id
from erpclaw_core.db import Money, MoneyText
from erpclaw_core.setup import create_company
from erpclaw_warehouse import tables as t
from conftest import IS_SQLITE_RUN, file_books


AT = datetime(2026, 11, 15, 12, 0, tzinfo=timezone.utc)


class Books:
    """A fresh company with one item to pick and pack."""

    def __init__(self, engine):
        self.engine = engine
        self.company = create_company(engine, f"Warehouse tables {new_id()[:8]}", "USD")
        self.item = new_id()
        with engine.begin() as conn:
            conn.execute(m.item.insert().values(id=self.item, company_id=self.company, name="Widget",
                                                unit="unit", standard_rate="1"))


@pytest.fixture
def books(engine):
    engine = file_books(engine)
    return Books(engine)


def refused(conn, statement, match: str) -> None:
    if match.startswith("uq_"):
        match = f"(?:{match}|UNIQUE constraint failed)"
    elif match.startswith("fk_"):
        match = f"(?:{match}|FOREIGN KEY constraint failed)"
    with pytest.raises(DBAPIError, match=match):
        with conn.begin_nested():
            conn.execute(statement)


def pick_row(books, number="PK-2026-00001", **over):
    row = {"id": new_id(), "company_id": books.company, "number": number, "order_id": new_id(),
           "order_number": "SO-2026-00001", "warehouse_id": new_id(), "status": "open", "created_by": "owner",
           "created_at": AT}
    row.update(over)
    return row


def line_row(books, pick, line_no=1, **over):
    row = {"id": new_id(), "company_id": books.company, "pick_id": pick, "line_no": line_no,
           "order_line_id": new_id(), "item_id": books.item, "to_pick": "10"}
    row.update(over)
    return row


def package_row(books, pick, number="PKG-2026-00001", **over):
    row = {"id": new_id(), "company_id": books.company, "number": number, "pick_id": pick, "status": "open",
           "created_at": AT}
    row.update(over)
    return row


def test_pick_number_status_and_operation_key(books):
    other = None
    if not IS_SQLITE_RUN:  # file books hold one company
        other = create_company(books.engine, f"Second books {new_id()[:8]}", "USD")
    with books.engine.begin() as conn:
        conn.execute(t.pick.insert().values(**pick_row(books)))
        refused(conn, t.pick.insert().values(**pick_row(books)), "uq_warehouse_pick_number")
        refused(conn, t.pick.insert().values(**pick_row(books, number="PK-2026-00002", status="draft")),
                "ck_warehouse_pick_status")
        for status in ("picked", "done", "cancelled"):
            conn.execute(t.pick.insert().values(**pick_row(books, number=f"PK-2026-{status}", status=status)))
        keyed = pick_row(books, number="PK-2026-00009", operation_key=new_id())
        conn.execute(t.pick.insert().values(**keyed))
        refused(conn, t.pick.insert().values(**{**keyed, "id": new_id(), "number": "PK-2026-00010"}),
                "uq_warehouse_pick_operation_key")
        if other is not None:  # the same number in another company
            conn.execute(t.pick.insert().values(
                **{**pick_row(books, operation_key=new_id()), "company_id": other, "id": new_id()}))
        conn.execute(t.pick.insert().values(**pick_row(books, number="PK-2026-00011")))  # a second null key


def test_pick_line_numbers_quantities_and_keys(books):
    with books.engine.begin() as conn:
        first = pick_row(books)
        conn.execute(t.pick.insert().values(**first))
        made = line_row(books, first["id"])
        conn.execute(t.pick_line.insert().values(**made))
        assert conn.execute(select(t.pick_line.c.picked).where(
            t.pick_line.c.id == made["id"])).scalar_one() == "0"  # the server default
        refused(conn, t.pick_line.insert().values(**{**made, "id": new_id()}), "uq_warehouse_pick_line_number")
        refused(conn, t.pick_line.insert().values(**{**made, "id": new_id(), "line_no": 0}),
                "ck_warehouse_pick_line_number")
        refused(conn, t.pick_line.insert().values(**{**made, "id": new_id(), "line_no": 2, "to_pick": "0"}),
                "ck_warehouse_pick_line_to_pick_positive")
        refused(conn, t.pick_line.insert().values(**{**made, "id": new_id(), "line_no": 2, "to_pick": "-2"}),
                "ck_warehouse_pick_line_to_pick_(positive|canonical)")
        refused(conn, t.pick_line.insert().values(**{**made, "id": new_id(), "line_no": 2, "to_pick": "1.0"}),
                "ck_warehouse_pick_line_to_pick_canonical")
        refused(conn, t.pick_line.insert().values(**{**made, "id": new_id(), "line_no": 2, "picked": "-1"}),
                "ck_warehouse_pick_line_picked")
        conn.execute(t.pick_line.insert().values(**{**made, "id": new_id(), "line_no": 2, "picked": "0.5",
                                                     "bin_id": new_id(), "lot_id": new_id(), "serial": "S-1"}))
        refused(conn, t.pick_line.insert().values(**{**made, "id": new_id(), "line_no": 3, "pick_id": new_id()}),
                "fk_warehouse_pick_line_pick")
        refused(conn, t.pick_line.insert().values(**{**made, "id": new_id(), "line_no": 3, "item_id": new_id()}),
                "fk_warehouse_pick_line_item")


def test_package_number_kind_status_and_barcode(books):
    with books.engine.begin() as conn:
        first = pick_row(books)
        conn.execute(t.pick.insert().values(**first))
        made = package_row(books, first["id"])
        conn.execute(t.package.insert().values(**made))
        assert conn.execute(select(t.package.c.kind).where(
            t.package.c.id == made["id"])).scalar_one() == "box"  # the server default
        refused(conn, t.package.insert().values(**{**made, "id": new_id()}), "uq_warehouse_package_number")
        refused(conn, t.package.insert().values(
            **{**made, "id": new_id(), "number": "PKG-2026-00002", "kind": "crate"}), "ck_warehouse_package_kind")
        for kind in ("pallet", "envelope"):
            conn.execute(t.package.insert().values(
                **{**made, "id": new_id(), "number": f"PKG-2026-{kind}", "kind": kind}))
        refused(conn, t.package.insert().values(
            **{**made, "id": new_id(), "number": "PKG-2026-00003", "status": "draft"}),
                "ck_warehouse_package_status")
        conn.execute(t.package.insert().values(
            **{**made, "id": new_id(), "number": "PKG-2026-00004", "status": "closed"}))
        barcoded = {**made, "id": new_id(), "number": "PKG-2026-00010", "barcode": "5901234123457"}
        conn.execute(t.package.insert().values(**barcoded))
        refused(conn, t.package.insert().values(**{**barcoded, "id": new_id(), "number": "PKG-2026-00011"}),
                "uq_warehouse_package_barcode")
        conn.execute(t.package.insert().values(
            **{**made, "id": new_id(), "number": "PKG-2026-00012"}))  # a second null barcode
        refused(conn, t.package.insert().values(
            **{**made, "id": new_id(), "number": "PKG-2026-00013", "pick_id": new_id()}),
                "fk_warehouse_package_pick")


def test_package_line_quantity_and_keys(books):
    with books.engine.begin() as conn:
        first = pick_row(books)
        conn.execute(t.pick.insert().values(**first))
        line = line_row(books, first["id"])
        conn.execute(t.pick_line.insert().values(**line))
        made = package_row(books, first["id"])
        conn.execute(t.package.insert().values(**made))
        row = {"id": new_id(), "company_id": books.company, "package_id": made["id"],
               "pick_line_id": line["id"], "item_id": books.item, "qty": "4"}
        conn.execute(t.package_line.insert().values(**row))
        refused(conn, t.package_line.insert().values(**{**row, "id": new_id(), "qty": "0"}),
                "ck_warehouse_package_line_qty_positive")
        refused(conn, t.package_line.insert().values(**{**row, "id": new_id(), "qty": "4.0"}),
                "ck_warehouse_package_line_qty_canonical")
        conn.execute(t.package_line.insert().values(**{**row, "id": new_id(), "lot_id": new_id()}))
        refused(conn, t.package_line.insert().values(**{**row, "id": new_id(), "package_id": new_id()}),
                "fk_warehouse_package_line_package")
        refused(conn, t.package_line.insert().values(**{**row, "id": new_id(), "pick_line_id": new_id()}),
                "fk_warehouse_package_line_pick_line")
        refused(conn, t.package_line.insert().values(**{**row, "id": new_id(), "item_id": new_id()}),
                "fk_warehouse_package_line_item")


def uniques(table) -> set:
    from sqlalchemy import UniqueConstraint

    return {tuple(c.name for c in u.columns) for u in table.constraints if isinstance(u, UniqueConstraint)}


def test_table_policies_uniques_and_company_keys():
    assert [table.name for table in t.TABLES] == list(
        ("warehouse_pick", "warehouse_pick_line", "warehouse_package", "warehouse_package_line"))
    for table in t.TABLES:
        assert table.info["owner"] == "warehouse", table.name
        assert table.info["runtime"].insert, table.name
        assert not table.info["runtime"].delete, table.name
        assert ("company_id", "id") in uniques(table), table.name
    assert {fk.column.table.name for fk in t.pick.c.company_id.foreign_keys} == {"company"}
    for table in (t.pick_line, t.package, t.package_line):
        references = [tuple(f.parent.name for f in fk.elements)
                      for fk in table.foreign_key_constraints if len(fk.elements) > 1]
        assert references and all(columns[0] == "company_id" for columns in references), table.name
    updates = {t.pick: ("status", "delivery_id"), t.pick_line: ("picked",)}
    for table in t.TABLES:  # a pick list's status and delivery, and a line's picked quantity: no other UPDATE, no lock
        assert table.info["runtime"].update == updates.get(table, ()), table.name
        assert table.info["runtime"].lock == (), table.name
    assert uniques(t.pick) >= {("company_id", "number"), ("operation_key",)}
    assert uniques(t.pick_line) >= {("pick_id", "line_no")}
    assert uniques(t.package) >= {("company_id", "number"), ("company_id", "barcode")}
    for table in t.TABLES:
        assert not [c for c in table.columns if isinstance(c.type, (Money, MoneyText))], table.name
