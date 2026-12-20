"""What the runtime login may do with the bin rows.

It may insert into both tables, and change a bin's code and active mark and a bin row's quantity,
which the bin services write; every other change and every removal is refused. The guards are the
second layer behind the grants: the owner, who holds every privilege, may change only the code and
the active mark, and the quantity, and is refused by the triggers themselves for the rest.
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

CASE = {"name": "bin runtime", "books": {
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
    """One bin with one stocked item, inserted as the owner."""
    with books.engine.begin() as conn:
        made = {"id": new_id(), "company_id": books.company, "warehouse_id": books.sym("@wh:main"),
                "code": "A-01", "kind": "bin", "active": True, "created_at": AT}
        conn.execute(t.bin.insert().values(**made))
        row = {"id": new_id(), "company_id": books.company, "bin_id": made["id"],
               "item_id": books.sym("@item:wire"), "qty": "40"}
        conn.execute(t.bin_stock.insert().values(**row))
        return {"bin": made["id"], "stock": row["id"]}


@pytest.mark.postgres_only("roles and grants")
def test_runtime_may_insert_and_change_only_what_the_bin_services_write(books, rt):
    ids = _seeded(books)
    with rt.begin() as conn:
        second = new_id()
        conn.execute(t.bin.insert().values(
            id=second, company_id=books.company, warehouse_id=books.sym("@wh:main"),
            code="A-02", kind="shelf", active=True, created_at=AT))
        assert conn.execute(select(t.bin.c.code).where(
            t.bin.c.code == "A-02")).scalar_one() == "A-02"
        conn.execute(t.bin.update().where(t.bin.c.id == ids["bin"]).values(code="A-01x"))
        conn.execute(t.bin.update().where(t.bin.c.id == ids["bin"]).values(active=False))
        assert conn.execute(select(t.bin.c.code, t.bin.c.active).where(
            t.bin.c.id == ids["bin"])).one() == ("A-01x", False)
        refused(conn, t.bin.update().where(
            t.bin.c.id == ids["bin"]).values(kind="rack"), "permission denied")
        refused(conn, t.bin.update().where(
            t.bin.c.id == ids["bin"]).values(warehouse_id=books.sym("@wh:main")),
                "permission denied")
        refused(conn, t.bin.delete().where(t.bin.c.id == ids["bin"]), "permission denied")
        conn.execute(t.bin_stock.insert().values(
            id=new_id(), company_id=books.company, bin_id=second,
            item_id=books.sym("@item:wire"), qty="2"))
        refused(conn, t.bin_stock.insert().values(
            id=new_id(), company_id=books.company, bin_id=second,
            item_id=books.sym("@item:wire"), qty="3"), "uq_stock_bin_stock_pair")
        conn.execute(t.bin_stock.update().where(t.bin_stock.c.id == ids["stock"]).values(qty="39"))
        assert conn.execute(select(t.bin_stock.c.qty).where(
            t.bin_stock.c.id == ids["stock"])).scalar_one() == Decimal("39")
        refused(conn, t.bin_stock.update().where(
            t.bin_stock.c.id == ids["stock"]).values(bin_id=second), "permission denied")
        refused(conn, t.bin_stock.delete().where(
            t.bin_stock.c.id == ids["stock"]), "permission denied")


@pytest.mark.postgres_only("roles and grants")
def test_owner_triggers_allow_only_the_named_changes(books):
    ids = _seeded(books)
    with books.engine.begin() as conn:
        conn.execute(t.bin.update().where(t.bin.c.id == ids["bin"]).values(code="A-01x", active=False))
        conn.execute(t.bin_stock.update().where(t.bin_stock.c.id == ids["stock"]).values(qty="39"))
        refused(conn, t.bin.update().where(
            t.bin.c.id == ids["bin"]).values(kind="rack"), "stock_bin: UPDATE refused")
        refused(conn, t.bin.update().where(
            t.bin.c.id == ids["bin"]).values(code="A-01y", kind="rack"), "stock_bin: UPDATE refused")
        refused(conn, t.bin.delete().where(t.bin.c.id == ids["bin"]), "stock_bin: DELETE refused")
        refused(conn, t.bin_stock.update().where(
            t.bin_stock.c.id == ids["stock"]).values(item_id=books.sym("@item:wire")),
                "stock_bin_stock: UPDATE refused")
        refused(conn, t.bin_stock.delete().where(
            t.bin_stock.c.id == ids["stock"]), "stock_bin_stock: DELETE refused")


@pytest.mark.postgres_only("roles and grants")
def test_runtime_holds_exactly_the_policy(books, rt, runtime_login):
    role = make_url(runtime_login).username
    with books.engine.connect() as conn:
        assert grants.privilege_differences(conn, role) == []
