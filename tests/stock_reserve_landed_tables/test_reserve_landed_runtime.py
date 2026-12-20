"""What the runtime login may do with the reservation and landed-cost rows.

It may insert into the five tables and may not change or remove any row: every such table is insert only
for the runtime role. The guards are the second layer behind the grants: the owner, who holds every
privilege, is refused by the triggers themselves.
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
from erpclaw_core import grants, models as m
from erpclaw_core.common import new_id
from erpclaw_core.db import make_engine
from erpclaw_stock import tables as t

DAY = date(2026, 5, 4)
AT = datetime(2026, 5, 4, 12, 0, tzinfo=timezone.utc)

CASE = {"name": "reserve landed runtime", "books": {
    "currency": "USD",
    "warehouses": {"@wh:main": {"name": "Main Store", "account": "@acct:inv"}},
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


def _seeded(books):
    """One row in each of the five tables, inserted as the owner, with its receipt entry."""
    with books.engine.begin() as conn:
        freight = conn.execute(select(m.account.c.id).where(
            m.account.c.company_id == books.company, m.account.c.root_type == "expense",
            m.account.c.is_group.is_(False)).limit(1)).scalar_one()
        receipt = {"id": new_id(), "company_id": books.company, "item_id": books.sym("@item:wire"),
                   "warehouse_id": books.sym("@wh:main"), "currency": "USD", "posting_date": DAY, "seq": 1,
                   "direction": "in", "qty": "10", "value": Decimal("120.00"), "qty_after": "10",
                   "value_after": Decimal("120.00"), "voucher_type": "stock_receipt", "voucher_id": "v-1",
                   "line_no": 1, "created_at": AT}
        conn.execute(t.entry.insert().values(**receipt))
        made = {"id": new_id(), "company_id": books.company, "number": "RSV-2026-00001",
                "item_id": books.sym("@item:wire"), "warehouse_id": books.sym("@wh:main"), "qty": "4",
                "purpose": "Job 12", "operation_key": new_id(), "created_by": "owner", "created_at": AT}
        conn.execute(t.reservation.insert().values(**made))
        use = {"id": new_id(), "company_id": books.company, "reservation_id": made["id"],
               "entry_id": receipt["id"], "qty": "1", "created_at": AT}
        conn.execute(t.reservation_use.insert().values(**use))
        release = {"id": new_id(), "company_id": books.company, "reservation_id": made["id"], "qty": "1",
                   "operation_key": new_id(), "created_by": "owner", "created_at": AT}
        conn.execute(t.reservation_release.insert().values(**release))
        voucher = {"id": new_id(), "company_id": books.company, "number": "LC-2026-00001",
                   "posting_date": DAY, "currency": "USD", "charge": Decimal("60.00"),
                   "bill_number": "BILL-2026-00001", "expense_account_id": freight, "split": "by_value",
                   "operation_key": new_id(), "created_by": "owner", "created_at": AT}
        conn.execute(t.landed_cost.insert().values(**voucher))
        line = {"id": new_id(), "company_id": books.company, "landed_cost_id": voucher["id"], "line_no": 1,
                "receipt_entry_id": receipt["id"], "item_id": books.sym("@item:wire"),
                "warehouse_id": books.sym("@wh:main"), "currency": "USD", "received_qty": "10",
                "on_hand_qty": "10", "share": Decimal("60.00"), "on_hand_share": Decimal("60.00"),
                "sold_share": Decimal("0.00")}
        conn.execute(t.landed_cost_line.insert().values(**line))
        return {"reservation": made["id"], "use": use["id"], "release": release["id"],
                "landed_cost": voucher["id"], "line": line["id"]}


@pytest.mark.postgres_only("roles and grants")
def test_runtime_may_insert_into_the_five_tables_but_not_change_or_remove(books, rt):
    ids = _seeded(books)
    with rt.begin() as conn:
        conn.execute(t.reservation.insert().values(
            id=new_id(), company_id=books.company, number="RSV-2026-00002",
            item_id=books.sym("@item:wire"), warehouse_id=books.sym("@wh:main"), qty="2",
            purpose="Job 13", operation_key=new_id(), created_by="owner", created_at=AT))
        assert conn.execute(select(t.reservation.c.number).where(
            t.reservation.c.number == "RSV-2026-00002")).scalar_one() == "RSV-2026-00002"
        refused(conn, t.reservation.update().where(
            t.reservation.c.id == ids["reservation"]).values(purpose="Job 14"), "permission denied")
        refused(conn, t.reservation.delete().where(
            t.reservation.c.id == ids["reservation"]), "permission denied")
        refused(conn, t.reservation_use.update().where(
            t.reservation_use.c.id == ids["use"]).values(qty="2"), "permission denied")
        refused(conn, t.reservation_use.delete().where(
            t.reservation_use.c.id == ids["use"]), "permission denied")
        refused(conn, t.reservation_release.update().where(
            t.reservation_release.c.id == ids["release"]).values(qty="2"), "permission denied")
        refused(conn, t.reservation_release.delete().where(
            t.reservation_release.c.id == ids["release"]), "permission denied")
        refused(conn, t.landed_cost.update().where(
            t.landed_cost.c.id == ids["landed_cost"]).values(split="equal"), "permission denied")
        refused(conn, t.landed_cost.delete().where(
            t.landed_cost.c.id == ids["landed_cost"]), "permission denied")
        refused(conn, t.landed_cost_line.update().where(
            t.landed_cost_line.c.id == ids["line"]).values(line_no=2), "permission denied")
        refused(conn, t.landed_cost_line.delete().where(
            t.landed_cost_line.c.id == ids["line"]), "permission denied")


@pytest.mark.postgres_only("roles and grants")
def test_owner_triggers_refuse_change_and_removal(books):
    ids = _seeded(books)
    with books.engine.begin() as conn:
        refused(conn, t.reservation.update().where(
            t.reservation.c.id == ids["reservation"]).values(purpose="Job 14"),
                "stock_reservation: UPDATE refused")
        refused(conn, t.reservation.delete().where(
            t.reservation.c.id == ids["reservation"]), "stock_reservation: DELETE refused")
        refused(conn, t.reservation_use.delete().where(
            t.reservation_use.c.id == ids["use"]), "stock_reservation_use: DELETE refused")
        refused(conn, t.reservation_release.delete().where(
            t.reservation_release.c.id == ids["release"]), "stock_reservation_release: DELETE refused")
        refused(conn, t.landed_cost.delete().where(
            t.landed_cost.c.id == ids["landed_cost"]), "stock_landed_cost: DELETE refused")
        refused(conn, t.landed_cost_line.delete().where(
            t.landed_cost_line.c.id == ids["line"]), "stock_landed_cost_line: DELETE refused")


@pytest.mark.postgres_only("roles and grants")
def test_runtime_holds_exactly_the_policy(books, rt, runtime_login):
    role = make_url(runtime_login).username
    with books.engine.connect() as conn:
        assert grants.privilege_differences(conn, role) == []
