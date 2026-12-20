"""The reservation and landed-cost tables' keys and checks refuse, through the books' own constraints.

Each refusal below is the database's: a duplicate key, a dangling reference or a value outside its check.
The value-only entry keeps its shape too: an `adj` entry carries no quantity, a value above zero and the
receipt entry it revalues, and every other entry keeps a quantity above zero.
"""
from __future__ import annotations

import sys
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError
from conftest import file_books


TESTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TESTS / "stock"))

import stock_fixtures as sf
from erpclaw_core import models as m
from erpclaw_core.common import new_id
from erpclaw_stock import tables as t

DAY = date(2026, 5, 4)
AT = datetime(2026, 5, 4, 12, 0, tzinfo=timezone.utc)

CASE = {"name": "reserve and landed tables", "books": {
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


@pytest.fixture
def freight(books):
    with books.engine.connect() as conn:
        return conn.execute(select(m.account.c.id).where(
            m.account.c.company_id == books.company, m.account.c.root_type == "expense",
            m.account.c.is_group.is_(False)).limit(1)).scalar_one()


def refused(conn, statement, match: str) -> None:
    if match.startswith("uq_"):
        match = f"(?:{match}|UNIQUE constraint failed)"
    elif match.startswith("fk_"):
        match = f"(?:{match}|FOREIGN KEY constraint failed)"
    with pytest.raises(DBAPIError, match=match):
        with conn.begin_nested():
            conn.execute(statement)


def reserve_row(books, number="RSV-2026-00001", **over):
    row = {"id": new_id(), "company_id": books.company, "number": number,
           "item_id": books.sym("@item:wire"), "warehouse_id": books.sym("@wh:main"), "qty": "40",
           "purpose": "Job 12", "order_number": None, "wanted_date": None, "operation_key": new_id(),
           "created_by": "owner", "created_at": AT}
    row.update(over)
    return row


def entry_row(books, seq=1, **over):
    row = {"id": new_id(), "company_id": books.company, "item_id": books.sym("@item:wire"),
           "warehouse_id": books.sym("@wh:main"), "currency": "USD", "posting_date": DAY, "seq": seq,
           "direction": "in", "qty": "10", "value": Decimal("120.00"), "qty_after": "10",
           "value_after": Decimal("120.00"), "voucher_type": "stock_receipt", "voucher_id": f"v-{seq}",
           "line_no": 1, "created_at": AT}
    row.update(over)
    return row


def landed_row(books, freight, number="LC-2026-00001", **over):
    row = {"id": new_id(), "company_id": books.company, "number": number, "posting_date": DAY,
           "currency": "USD", "charge": Decimal("60.00"), "bill_number": "BILL-2026-00001",
           "expense_account_id": freight, "split": "by_value", "operation_key": new_id(),
           "created_by": "owner", "created_at": AT}
    row.update(over)
    return row


def test_reservation_keys_and_purpose(books):
    with books.engine.begin() as conn:
        first = reserve_row(books)
        conn.execute(t.reservation.insert().values(**first))
        refused(conn, t.reservation.insert().values(**reserve_row(books)), "uq_stock_reservation_number")
        conn.execute(t.reservation.insert().values(
            **reserve_row(books, "RSV-2026-00002", order_number="SO-2026-00009",
                          wanted_date=date(2026, 6, 1))))
        refused(conn, t.reservation.insert().values(**reserve_row(books, "RSV-2026-00003", purpose="")),
                "ck_stock_reservation_purpose")
        refused(conn, t.reservation.insert().values(
            **reserve_row(books, "RSV-2026-00004", operation_key=first["operation_key"])),
                "uq_stock_reservation_operation_key")
        refused(conn, t.reservation.insert().values(
            **reserve_row(books, "RSV-2026-00005", item_id=new_id())), "fk_stock_reservation_item")
        refused(conn, t.reservation.insert().values(
            **reserve_row(books, "RSV-2026-00006", warehouse_id=new_id())),
                "fk_stock_reservation_warehouse")
        refused(conn, t.reservation.insert().values(
            **reserve_row(books, "RSV-2026-00007", qty="0")), "ck_stock_reservation_qty_positive")
        refused(conn, t.reservation.insert().values(
            **reserve_row(books, "RSV-2026-00008", qty="40.00001")), "ck_stock_reservation_qty_canonical")


def test_reservation_keeps_an_unknown_order_number_as_text(books):
    """The order number is text with no reference: a number no sales order holds inserts fine."""
    referred = {e.column.table.name for fk in t.reservation.foreign_key_constraints for e in fk.elements}
    assert referred == {"company", "item", "stock_warehouse"}
    with books.engine.begin() as conn:
        conn.execute(t.reservation.insert().values(
            **reserve_row(books, order_number="SO-2026-00999")))


def test_reservation_use_and_release_keys(books):
    with books.engine.begin() as conn:
        made = reserve_row(books)
        conn.execute(t.reservation.insert().values(**made))
        first = entry_row(books, seq=1, direction="out", voucher_id="sale-1")
        second = entry_row(books, seq=2, direction="out", voucher_id="sale-1")
        conn.execute(t.entry.insert().values(**first))
        conn.execute(t.entry.insert().values(**second))
        conn.execute(t.reservation_use.insert().values(
            id=new_id(), company_id=books.company, reservation_id=made["id"], entry_id=first["id"],
            qty="4", created_at=AT))
        refused(conn, t.reservation_use.insert().values(
            id=new_id(), company_id=books.company, reservation_id=made["id"], entry_id=first["id"],
            qty="1", created_at=AT), "uq_stock_reservation_use_entry")
        refused(conn, t.reservation_use.insert().values(
            id=new_id(), company_id=books.company, reservation_id=new_id(), entry_id=second["id"],
            qty="1", created_at=AT), "fk_stock_reservation_use_reservation")
        refused(conn, t.reservation_use.insert().values(
            id=new_id(), company_id=books.company, reservation_id=made["id"], entry_id=new_id(),
            qty="1", created_at=AT), "fk_stock_reservation_use_entry")
        refused(conn, t.reservation_use.insert().values(
            id=new_id(), company_id=books.company, reservation_id=made["id"], entry_id=second["id"],
            qty="0", created_at=AT), "ck_stock_reservation_use_qty_positive")
        release = {"id": new_id(), "company_id": books.company, "reservation_id": made["id"], "qty": "36",
                   "operation_key": new_id(), "created_by": "owner", "created_at": AT}
        conn.execute(t.reservation_release.insert().values(**release))
        refused(conn, t.reservation_release.insert().values(
            **{**release, "id": new_id()}), "uq_stock_reservation_release_operation_key")
        refused(conn, t.reservation_release.insert().values(
            **{**release, "id": new_id(), "operation_key": new_id(), "reservation_id": new_id()}),
                "fk_stock_reservation_release_reservation")
        refused(conn, t.reservation_release.insert().values(
            **{**release, "id": new_id(), "operation_key": new_id(), "qty": "0"}),
                "ck_stock_reservation_release_qty_positive")


def test_landed_cost_keys_and_charge(books, freight):
    with books.engine.begin() as conn:
        first = landed_row(books, freight)
        conn.execute(t.landed_cost.insert().values(**first))
        refused(conn, t.landed_cost.insert().values(**landed_row(books, freight)),
                "uq_stock_landed_cost_number")
        refused(conn, t.landed_cost.insert().values(
            **{**landed_row(books, freight, "LC-2026-00002"), "operation_key": first["operation_key"]}),
                "uq_stock_landed_cost_operation_key")
        for split in ("by_qty", "equal"):
            conn.execute(t.landed_cost.insert().values(
                **landed_row(books, freight, f"LC-split-{split}", split=split)))
        refused(conn, t.landed_cost.insert().values(
            **landed_row(books, freight, "LC-2026-00003", split="manual")), "ck_stock_landed_cost_split")
        refused(conn, t.landed_cost.insert().values(
            **landed_row(books, freight, "LC-2026-00004", charge=Decimal("0.00"))),
                "ck_stock_landed_cost_charge_sign")
        refused(conn, t.landed_cost.insert().values(
            **landed_row(books, freight, "LC-2026-00005", charge=Decimal("60.0"))),
                "ck_stock_landed_cost_charge_scale")
        refused(conn, t.landed_cost.insert().values(
            **landed_row(books, freight, "LC-2026-00006", expense_account_id=new_id())),
                "fk_stock_landed_cost_expense_account")


def test_landed_cost_line_keys_and_shares(books, freight):
    with books.engine.begin() as conn:
        voucher = landed_row(books, freight)
        other = landed_row(books, freight, "LC-2026-00002")
        conn.execute(t.landed_cost.insert().values(**voucher))
        conn.execute(t.landed_cost.insert().values(**other))
        first = entry_row(books, seq=1)
        second = entry_row(books, seq=2)
        spare = entry_row(books, seq=3)
        conn.execute(t.entry.insert().values(**first))
        conn.execute(t.entry.insert().values(**second))
        conn.execute(t.entry.insert().values(**spare))
        line = {"id": new_id(), "company_id": books.company, "landed_cost_id": voucher["id"], "line_no": 1,
                "receipt_entry_id": first["id"], "item_id": books.sym("@item:wire"),
                "warehouse_id": books.sym("@wh:main"), "currency": "USD", "received_qty": "10",
                "on_hand_qty": "6", "share": Decimal("60.00"), "on_hand_share": Decimal("36.00"),
                "sold_share": Decimal("24.00")}
        conn.execute(t.landed_cost_line.insert().values(**line))
        refused(conn, t.landed_cost_line.insert().values(
            **{**line, "id": new_id(), "landed_cost_id": other["id"], "line_no": 1}),
                "uq_stock_landed_cost_line_receipt_entry")
        conn.execute(t.landed_cost_line.insert().values(
            **{**line, "id": new_id(), "line_no": 2, "receipt_entry_id": second["id"],
               "on_hand_qty": "0", "on_hand_share": Decimal("0.00"), "sold_share": Decimal("60.00")}))
        refused(conn, t.landed_cost_line.insert().values(
            **{**line, "id": new_id(), "line_no": 2, "receipt_entry_id": spare["id"]}),
                "uq_stock_landed_cost_line_number")
        refused(conn, t.landed_cost_line.insert().values(
            **{**line, "id": new_id(), "line_no": 0, "receipt_entry_id": spare["id"]}),
                "ck_stock_landed_cost_line_number")
        refused(conn, t.landed_cost_line.insert().values(
            **{**line, "id": new_id(), "line_no": 3, "receipt_entry_id": spare["id"],
               "on_hand_qty": "-1"}), "ck_stock_landed_cost_line_on_hand_qty")
        refused(conn, t.landed_cost_line.insert().values(
            **{**line, "id": new_id(), "line_no": 3, "receipt_entry_id": spare["id"],
               "share": Decimal("60.0")}), "ck_stock_landed_cost_line_share_scale")
        refused(conn, t.landed_cost_line.insert().values(
            **{**line, "id": new_id(), "line_no": 3, "receipt_entry_id": spare["id"],
               "sold_share": Decimal("-1.00")}), "ck_stock_landed_cost_line_sold_share_sign")
        refused(conn, t.landed_cost_line.insert().values(
            **{**line, "id": new_id(), "line_no": 3, "receipt_entry_id": new_id()}),
                "fk_stock_landed_cost_line_receipt_entry")
        refused(conn, t.landed_cost_line.insert().values(
            **{**line, "id": new_id(), "line_no": 3, "receipt_entry_id": spare["id"],
               "landed_cost_id": new_id()}), "fk_stock_landed_cost_line_landed_cost")
        refused(conn, t.landed_cost_line.insert().values(
            **{**line, "id": new_id(), "line_no": 3, "receipt_entry_id": spare["id"],
               "item_id": new_id()}), "fk_stock_landed_cost_line_item")


def test_value_only_entry_shape(books):
    with books.engine.begin() as conn:
        receipt = entry_row(books, seq=1)
        conn.execute(t.entry.insert().values(**receipt))
        good = entry_row(books, seq=2, direction="adj", qty="0", value=Decimal("36.00"),
                         qty_after="10", value_after=Decimal("156.00"), voucher_type="stock_landed_cost",
                         voucher_id="lc-1", against_entry_id=receipt["id"])
        conn.execute(t.entry.insert().values(**good))
        refused(conn, t.entry.insert().values(
            **entry_row(books, seq=3, direction="adj", qty="1", value=Decimal("1.00"),
                         voucher_type="stock_landed_cost", voucher_id="lc-1",
                         against_entry_id=receipt["id"])),
                "ck_stock_entry_adj|ck_stock_ledger_entry_qty_positive")
        refused(conn, t.entry.insert().values(
            **entry_row(books, seq=3, direction="adj", qty="0", value=Decimal("1.00"),
                         voucher_type="stock_landed_cost", voucher_id="lc-1")), "ck_stock_entry_adj")
        refused(conn, t.entry.insert().values(
            **entry_row(books, seq=3, direction="adj", qty="0", value=Decimal("0.00"),
                         voucher_type="stock_landed_cost", voucher_id="lc-1",
                         against_entry_id=receipt["id"])), "ck_stock_entry_adj")
        refused(conn, t.entry.insert().values(**entry_row(books, seq=3, direction="out", qty="0")),
                "ck_stock_ledger_entry_qty_positive")
        refused(conn, t.entry.insert().values(**entry_row(books, seq=3, direction="up")),
                "ck_stock_entry_direction")
        conn.execute(t.entry.insert().values(**entry_row(books, seq=3, direction="out", qty="2")))


def uniques(table) -> set:
    from sqlalchemy import UniqueConstraint

    return {tuple(c.name for c in u.columns) for u in table.constraints if isinstance(u, UniqueConstraint)}


def test_new_table_policies_uniques_and_company_keys():
    assert [table.name for table in t.TABLES[19:24]] == [
        "stock_reservation", "stock_reservation_use", "stock_reservation_release", "stock_landed_cost",
        "stock_landed_cost_line"]
    for table in t.TABLES[19:24]:
        assert table.info["owner"] == "stock", table.name
        policy = table.info["runtime"]
        assert policy.insert, table.name
        assert not policy.update and not policy.delete, table.name
        assert ("company_id", "id") in uniques(table), table.name
        references = [tuple(f.parent.name for f in fk.elements)
                      for fk in table.foreign_key_constraints if len(fk.elements) > 1]
        assert references and all(columns[0] == "company_id" for columns in references), table.name
    assert uniques(t.reservation) >= {("company_id", "number"), ("operation_key",)}
    assert uniques(t.reservation_use) >= {("entry_id",)}
    assert uniques(t.reservation_release) >= {("operation_key",)}
    assert uniques(t.landed_cost) >= {("company_id", "number"), ("operation_key",)}
    assert uniques(t.landed_cost_line) >= {("receipt_entry_id", "round"), ("landed_cost_id", "line_no")}
