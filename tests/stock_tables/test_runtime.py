"""What the runtime login may do with the new and changed stock rows.

It may rename a warehouse and move the default flag, delete a barcode, and insert every new row; it may
change or remove nothing else. The guards are the second layer behind the grants: the owner, who holds every
privilege, is refused by the triggers themselves where they forbid the change.
"""
from __future__ import annotations

import sys
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from conftest import file_books


TESTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TESTS / "stock"))

import stock_fixtures as sf
from erpclaw_core import grants
from erpclaw_core.common import new_id
from erpclaw_core.db import make_engine
from erpclaw_stock import tables as t

DAY = date(2026, 5, 4)
AT = datetime(2026, 5, 4, 12, 0, tzinfo=timezone.utc)

CASE = {"name": "stock runtime", "books": {
    "currency": "USD",
    "warehouses": {"@wh:main": {"name": "Main Store", "account": "@acct:inv"},
                   "@wh:back": {"name": "Back Store", "account": "@acct:inv"}},
    "items": {"@item:wire": {"method": "moving_average"}},
    "default_warehouse": "@wh:main",
}, "before": []}


@pytest.fixture
def books(engine):
    engine = file_books(engine)
    return sf.Books(engine, CASE)


@pytest.fixture
def rt(engine, runtime_login):
    eng = make_engine(runtime_login)
    yield eng
    eng.dispose()


def refused(conn, statement, match: str) -> None:
    with pytest.raises(DBAPIError, match=match):
        with conn.begin_nested():
            conn.execute(statement)


def test_runtime_may_rename_a_warehouse_and_move_its_default_flag(books, rt):
    main, back = books.sym("@wh:main"), books.sym("@wh:back")
    with rt.begin() as conn:
        conn.execute(t.warehouse.update().where(t.warehouse.c.id == main).values(name="Renamed Store"))
        conn.execute(t.warehouse.update().where(t.warehouse.c.id == main).values(is_default=False))
        conn.execute(t.warehouse.update().where(t.warehouse.c.id == back).values(is_default=True))
    with books.engine.connect() as conn:
        rows = {row[0]: (row[1], row[2]) for row in conn.execute(select(
            t.warehouse.c.id, t.warehouse.c.name, t.warehouse.c.is_default).where(
            t.warehouse.c.id.in_([main, back])))}
        assert rows == {main: ("Renamed Store", False), back: ("Back Store", True)}


@pytest.mark.postgres_only("roles and grants")
def test_runtime_may_not_change_anything_else_about_a_warehouse(books, rt):
    main = books.sym("@wh:main")
    with rt.begin() as conn:
        refused(conn, t.warehouse.update().where(t.warehouse.c.id == main).values(position=9),
                "permission denied")
        refused(conn, t.warehouse.update().where(t.warehouse.c.id == main).values(account_id=new_id()),
                "permission denied")
        refused(conn, t.warehouse.update().where(t.warehouse.c.id == main).values(
            name="Renamed Store", position=9), "permission denied")
        refused(conn, t.warehouse.delete().where(t.warehouse.c.id == main), "permission denied")


@pytest.mark.postgres_only("roles and grants")
def test_owner_trigger_permits_the_rename_and_refuses_the_rest(books):
    main, back = books.sym("@wh:main"), books.sym("@wh:back")
    with books.engine.begin() as conn:
        conn.execute(t.warehouse.update().where(t.warehouse.c.id == main).values(name="Renamed Store"))
        assert conn.execute(select(t.warehouse.c.name).where(
            t.warehouse.c.id == main)).scalar_one() == "Renamed Store"
        conn.execute(t.warehouse.update().where(t.warehouse.c.id == main).values(is_default=False))
        conn.execute(t.warehouse.update().where(t.warehouse.c.id == back).values(is_default=True))
        assert conn.execute(select(t.warehouse.c.id).where(
            t.warehouse.c.company_id == books.company, t.warehouse.c.is_default)).scalar_one() == back
        conn.execute(t.warehouse.update().where(t.warehouse.c.id == back).values(is_default=False))
        conn.execute(t.warehouse.update().where(t.warehouse.c.id == main).values(is_default=True))
        refused(conn, t.warehouse.update().where(t.warehouse.c.id == main).values(account_id=new_id()),
                "stock_warehouse: UPDATE refused")
        refused(conn, t.warehouse.update().where(t.warehouse.c.id == main).values(position=9),
                "stock_warehouse: UPDATE refused")
        refused(conn, t.warehouse.delete().where(t.warehouse.c.id == main), "stock_warehouse: DELETE refused")


def barcode_row(books, code="code-1"):
    return {"id": new_id(), "company_id": books.company, "code": code, "kind": "plain",
            "item_id": books.sym("@item:wire"), "created_at": AT}


@pytest.mark.postgres_only("roles and grants")
def test_runtime_may_delete_but_not_change_a_barcode(books, rt):
    with books.engine.begin() as conn:
        conn.execute(t.barcode.insert().values(**barcode_row(books)))
    with rt.begin() as conn:
        refused(conn, t.barcode.update().where(t.barcode.c.code == "code-1").values(code="code-2"),
                "permission denied")
        conn.execute(t.barcode.delete().where(t.barcode.c.code == "code-1"))
        assert conn.execute(select(t.barcode.c.id).where(t.barcode.c.code == "code-1")).first() is None
    with books.engine.begin() as conn:
        conn.execute(t.barcode.insert().values(**barcode_row(books)))
        refused(conn, t.barcode.update().where(t.barcode.c.code == "code-1").values(code="code-2"),
                "stock_barcode: UPDATE refused")
        conn.execute(t.barcode.delete().where(t.barcode.c.code == "code-1"))
        assert conn.execute(select(t.barcode.c.id).where(t.barcode.c.code == "code-1")).first() is None


@pytest.mark.postgres_only("roles and grants")
def test_runtime_may_insert_a_new_row_but_not_change_or_remove_one(books, rt):
    row = {"id": new_id(), "company_id": books.company, "item_id": books.sym("@item:wire"), "number": "LOT-1",
           "created_at": AT}
    with rt.begin() as conn:
        conn.execute(t.lot.insert().values(**row))
        assert conn.execute(select(t.lot.c.number).where(t.lot.c.id == row["id"])).scalar_one() == "LOT-1"
        refused(conn, t.lot.update().where(t.lot.c.id == row["id"]).values(number="LOT-2"),
                "permission denied")
        refused(conn, t.lot.delete().where(t.lot.c.id == row["id"]), "permission denied")


def _seeded(books):
    """One row in every other new table, inserted as the owner."""
    main, back = books.sym("@wh:main"), books.sym("@wh:back")
    with books.engine.begin() as conn:
        lot = {"id": new_id(), "company_id": books.company, "item_id": books.sym("@item:wire"),
               "number": "LOT-1", "created_at": AT}
        conn.execute(t.lot.insert().values(**lot))
        serial = {"id": new_id(), "company_id": books.company, "item_id": books.sym("@item:wire"),
                  "number": "S-1", "created_at": AT}
        conn.execute(t.serial.insert().values(**serial))
        request = {"id": new_id(), "company_id": books.company, "number": "REQ-1", "request_date": DAY,
                   "source_warehouse_id": main, "target_warehouse_id": back, "created_at": AT}
        conn.execute(t.request.insert().values(**request))
        conn.execute(t.request_line.insert().values(
            id=new_id(), company_id=books.company, request_id=request["id"], line_no=1,
            item_id=books.sym("@item:wire"), qty="5"))
        voucher = {"id": new_id(), "company_id": books.company, "kind": "move", "number": "V-1",
                   "posting_date": DAY, "created_at": AT}
        conn.execute(t.voucher.insert().values(**voucher))
        conn.execute(t.move.insert().values(
            id=new_id(), company_id=books.company, voucher_id=voucher["id"], source_warehouse_id=main,
            target_warehouse_id=back, request_id=request["id"]))
        plan = {"id": new_id(), "company_id": books.company, "number": "CP-1",
                "warehouse_id": main, "plan_date": DAY, "created_at": AT}
        conn.execute(t.count_plan.insert().values(**plan))
        conn.execute(t.count_line.insert().values(
            id=new_id(), company_id=books.company, plan_id=plan["id"], line_no=1,
            item_id=books.sym("@item:wire"), currency="USD", expected_qty="10",
            expected_value=Decimal("10.00"), head_seq=1))
        category = {"id": new_id(), "company_id": books.company, "name": "Copper", "parent_id": None,
                    "created_at": AT}
        conn.execute(t.category.insert().values(**category))
        conn.execute(t.category_item.insert().values(
            id=new_id(), company_id=books.company, category_id=category["id"],
            item_id=books.sym("@item:wire")))
        return {"lot": lot["id"], "serial": serial["id"], "request": request["id"], "voucher": voucher["id"],
                "plan": plan["id"], "category": category["id"]}


@pytest.mark.postgres_only("roles and grants")
def test_runtime_may_not_update_any_other_new_row(books, rt):
    ids = _seeded(books)
    changes = [(t.serial, ids["serial"], {"number": "S-2"}), (t.request, ids["request"], {"number": "REQ-2"}),
               (t.request_line, None, {"qty": "6"}), (t.move, None, {"request_id": None}),
               (t.count_plan, ids["plan"], {"number": "CP-2"}), (t.count_line, None, {"head_seq": 2}),
               (t.category, ids["category"], {"name": "Steel"}),
               (t.category_item, None, {"item_id": books.sym("@item:wire")}),
               (t.voucher, ids["voucher"], {"reason": "planted"}), (t.voucher_line, None, {"unit": "box"})]
    with rt.begin() as conn:
        refused(conn, t.lot.update().where(t.lot.c.id == ids["lot"]).values(number="LOT-2"),
                "permission denied")
        refused(conn, t.lot.delete().where(t.lot.c.id == ids["lot"]), "permission denied")
        for table, key, values in changes:
            where = table.c.id == key if key else table.c.company_id == books.company
            refused(conn, table.update().where(where).values(**values), "permission denied")


@pytest.mark.postgres_only("roles and grants")
def test_changed_tables_keep_their_guards(books):
    with books.engine.begin() as conn:
        made = {"id": new_id(), "company_id": books.company, "item_id": books.sym("@item:wire"),
                "warehouse_id": books.sym("@wh:main"), "currency": "USD", "posting_date": DAY, "seq": 1,
                "direction": "in", "qty": "10", "value": Decimal("10.00"), "qty_after": "10",
                "value_after": Decimal("10.00"), "voucher_type": "stock_receipt", "voucher_id": "v-1",
                "line_no": 1, "created_at": AT}
        conn.execute(t.entry.insert().values(**made))
        layer = {"id": new_id(), "company_id": books.company, "entry_id": made["id"],
                 "item_id": books.sym("@item:wire"), "warehouse_id": books.sym("@wh:main"), "currency": "USD",
                 "qty": "10", "value": Decimal("10.00")}
        conn.execute(t.layer.insert().values(**{**layer, "group_id": layer["id"]}))
        voucher = {"id": new_id(), "company_id": books.company, "kind": "count", "number": "V-1",
                   "posting_date": DAY, "created_at": AT}
        conn.execute(t.voucher.insert().values(**voucher))
        conn.execute(t.voucher_line.insert().values(
            id=new_id(), company_id=books.company, voucher_id=voucher["id"], line_no=1,
            item_id=books.sym("@item:wire"), warehouse_id=books.sym("@wh:main"), currency="USD",
            qty_moved="1", direction="in", value=Decimal("1.00")))
        refused(conn, t.entry.update().where(t.entry.c.id == made["id"]).values(unit="box"),
                "stock_ledger_entry: UPDATE refused")
        refused(conn, t.layer.update().where(t.layer.c.id == layer["id"]).values(lot_id=None),
                "stock_layer: UPDATE refused")
        refused(conn, t.voucher.update().where(t.voucher.c.id == voucher["id"]).values(reason="planted"),
                "stock_voucher: UPDATE refused")
        refused(conn, t.voucher_line.update().where(
            t.voucher_line.c.voucher_id == voucher["id"]).values(unit="box"),
                "stock_voucher_line: UPDATE refused")
        refused(conn, t.entry.delete().where(t.entry.c.id == made["id"]), "stock_ledger_entry: DELETE refused")


@pytest.mark.postgres_only("roles and grants")
def test_runtime_holds_exactly_the_policy(books, rt, runtime_login):
    role = make_url(runtime_login).username
    with books.engine.connect() as conn:
        assert grants.privilege_differences(conn, role) == []
