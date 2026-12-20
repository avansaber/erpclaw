"""What the runtime login may do with the warehouse rows.

Tables only: no code moves a row, so it may insert in every table and change nothing; each UPDATE and
DELETE is refused by its grants. The guards are the second layer behind the grants: the owner, who holds every
privilege, may make the named updates and is refused by the triggers themselves where they forbid the change.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from erpclaw_core import grants
from erpclaw_core import models as m
from erpclaw_core.common import new_id
from erpclaw_core.db import make_engine
from erpclaw_core.setup import create_company
from erpclaw_warehouse import tables as t
from conftest import file_books


AT = datetime(2026, 11, 15, 12, 0, tzinfo=timezone.utc)


class Books:
    """A fresh company with one item to pick and pack."""

    def __init__(self, engine):
        self.engine = engine
        self.company = create_company(engine, f"Warehouse runtime {new_id()[:8]}", "USD")
        self.item = new_id()
        with engine.begin() as conn:
            conn.execute(m.item.insert().values(id=self.item, company_id=self.company, name="Widget",
                                                unit="unit", standard_rate="1"))


@pytest.fixture
def books(engine):
    engine = file_books(engine)
    return Books(engine)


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
    """One pick with one line, one package with one line, inserted as the owner."""
    with books.engine.begin() as conn:
        made = {"id": new_id(), "company_id": books.company, "number": "PK-2026-00001",
                "order_id": new_id(), "order_number": "SO-2026-00001", "warehouse_id": new_id(),
                "status": "open", "created_by": "owner", "created_at": AT}
        conn.execute(t.pick.insert().values(**made))
        line = {"id": new_id(), "company_id": books.company, "pick_id": made["id"], "line_no": 1,
                "order_line_id": new_id(), "item_id": books.item, "to_pick": "10"}
        conn.execute(t.pick_line.insert().values(**line))
        package = {"id": new_id(), "company_id": books.company, "number": "PKG-2026-00001",
                   "pick_id": made["id"], "status": "open", "created_at": AT}
        conn.execute(t.package.insert().values(**package))
        packed = {"id": new_id(), "company_id": books.company, "package_id": package["id"],
                  "pick_line_id": line["id"], "item_id": books.item, "qty": "4"}
        conn.execute(t.package_line.insert().values(**packed))
        return {"pick": made["id"], "line": line["id"], "package": package["id"], "packed": packed["id"]}


def test_runtime_may_insert_in_every_table(books, rt):
    pick_id, line_id, package_id = new_id(), new_id(), new_id()
    with rt.begin() as conn:
        conn.execute(t.pick.insert().values(
            id=pick_id, company_id=books.company, number="PK-2026-00001", order_id=new_id(),
            order_number="SO-2026-00001", warehouse_id=new_id(), status="open", created_by="owner",
            created_at=AT))
        conn.execute(t.pick_line.insert().values(
            id=line_id, company_id=books.company, pick_id=pick_id, line_no=1, order_line_id=new_id(),
            item_id=books.item, to_pick="10"))
        conn.execute(t.package.insert().values(
            id=package_id, company_id=books.company, number="PKG-2026-00001", pick_id=pick_id,
            status="open", created_at=AT))
        conn.execute(t.package_line.insert().values(
            id=new_id(), company_id=books.company, package_id=package_id, pick_line_id=line_id,
            item_id=books.item, qty="4"))
        assert conn.execute(select(t.pick.c.number).where(t.pick.c.id == pick_id)).scalar_one() == \
            "PK-2026-00001"


@pytest.mark.postgres_only("roles and grants")
def test_runtime_may_not_move_a_pick(books, rt):
    ids = _seeded(books)
    with rt.begin() as conn:
        refused(conn, t.pick.update().where(t.pick.c.id == ids["pick"]).values(
            status="picked", picker="Jo", delivery_id=new_id()), "permission denied")
        refused(conn, t.pick.update().where(t.pick.c.id == ids["pick"]).values(number="PK-2026-00002"),
                "permission denied")
        refused(conn, t.pick.delete().where(t.pick.c.id == ids["pick"]), "permission denied")
        row = conn.execute(select(t.pick.c.status, t.pick.c.picker, t.pick.c.delivery_id).where(
            t.pick.c.id == ids["pick"])).one()
        assert tuple(row) == ("open", None, None)


@pytest.mark.postgres_only("roles and grants")
def test_runtime_may_not_move_a_line_a_package_or_a_packed_line(books, rt):
    ids = _seeded(books)
    with rt.begin() as conn:
        refused(conn, t.pick_line.update().where(t.pick_line.c.id == ids["line"]).values(to_pick="11"),
                "permission denied")
        refused(conn, t.pick_line.delete().where(t.pick_line.c.id == ids["line"]), "permission denied")
        refused(conn, t.package.update().where(t.package.c.id == ids["package"]).values(status="closed"),
                "permission denied")
        refused(conn, t.package.delete().where(t.package.c.id == ids["package"]), "permission denied")
        refused(conn, t.package_line.update().where(t.package_line.c.id == ids["packed"]).values(qty="5"),
                "permission denied")
        refused(conn, t.package_line.delete().where(t.package_line.c.id == ids["packed"]), "permission denied")


@pytest.mark.postgres_only("roles and grants")
def test_owner_triggers_permit_the_named_updates_and_refuse_the_rest(books):
    ids = _seeded(books)
    with books.engine.begin() as conn:
        conn.execute(t.pick.update().where(t.pick.c.id == ids["pick"]).values(
            status="picked", picker="Jo", delivery_id=new_id()))
        refused(conn, t.pick.update().where(t.pick.c.id == ids["pick"]).values(number="PK-2026-00002"),
                "warehouse_pick: UPDATE refused")
        refused(conn, t.pick.delete().where(t.pick.c.id == ids["pick"]), "warehouse_pick: DELETE refused")
        conn.execute(t.pick_line.update().where(t.pick_line.c.id == ids["line"]).values(picked="10"))
        refused(conn, t.pick_line.update().where(t.pick_line.c.id == ids["line"]).values(to_pick="11"),
                "warehouse_pick_line: UPDATE refused")
        refused(conn, t.pick_line.delete().where(t.pick_line.c.id == ids["line"]),
                "warehouse_pick_line: DELETE refused")
        conn.execute(t.package.update().where(t.package.c.id == ids["package"]).values(status="closed"))
        refused(conn, t.package.update().where(t.package.c.id == ids["package"]).values(kind="pallet"),
                "warehouse_package: UPDATE refused")
        refused(conn, t.package.delete().where(t.package.c.id == ids["package"]),
                "warehouse_package: DELETE refused")
        refused(conn, t.package_line.update().where(t.package_line.c.id == ids["packed"]).values(qty="5"),
                "warehouse_package_line: UPDATE refused")
        refused(conn, t.package_line.delete().where(t.package_line.c.id == ids["packed"]),
                "warehouse_package_line: DELETE refused")


@pytest.mark.postgres_only("roles and grants")
def test_runtime_holds_exactly_the_policy(books, rt, runtime_login):
    role = make_url(runtime_login).username
    with books.engine.connect() as conn:
        assert grants.privilege_differences(conn, role) == []
