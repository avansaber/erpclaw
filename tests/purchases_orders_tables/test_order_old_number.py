"""The old system's order number: written once at the insert and never changed, not in the runtime update grant,
and empty on the orders of books that upgrade."""
from __future__ import annotations

import importlib.util
from datetime import date, datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from conftest import drop_everything
from erpclaw_core.common import new_id
from erpclaw_core.db import make_engine
from erpclaw_core.migrate import branch_scripts, core_head, upgrade
from erpclaw_core.plugins import REGISTRY, load_plugins
from erpclaw_purchases import order_tables as ot

import purchases_orders_helpers as helpers

NOW = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)


def _insert(engine, cid: str, sid: str, number: str, **over) -> str:
    order = helpers.order_row(cid, sid, number, **over)
    with engine.begin() as conn:
        conn.execute(ot.purchase_order.insert().values(**order))
    return order["id"]


@pytest.mark.postgres_only("roles and grants")
def test_the_old_number_never_changes(engine, runtime_login):
    cid = helpers.company(engine)["id"]
    sid = helpers.supplier(engine)["id"]
    kept = _insert(engine, cid, sid, "PO-2026-00001", import_ref="OLD-1")
    empty = _insert(engine, cid, sid, "PO-2026-00002")
    for oid, value in ((kept, "OLD-2"), (empty, "OLD-3")):
        with pytest.raises(DBAPIError, match="purchase_order"):
            with engine.begin() as conn:
                conn.execute(ot.purchase_order.update().where(ot.purchase_order.c.id == oid).values(
                    import_ref=value))
    assert "import_ref" not in ot.purchase_order.info["runtime"].update
    rt = make_engine(runtime_login)
    try:
        with pytest.raises(DBAPIError, match="permission denied"):
            with rt.begin() as conn:
                conn.execute(ot.purchase_order.update().where(ot.purchase_order.c.id == empty).values(
                    import_ref="OLD-4"))
    finally:
        rt.dispose()


def _migration():
    import erpclaw_purchases

    path = Path(erpclaw_purchases.__file__).parent / "migrations/versions/purchases_0008_order_import_ref.py"
    spec = importlib.util.spec_from_file_location("purchases_0008_module", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.postgres_only("migration history")
def test_books_with_orders_gain_an_empty_old_number(engine):
    load_plugins()
    scripts = branch_scripts(REGISTRY.plugins["purchases"].migrations)
    assert len([s for s in scripts if s.is_head]) == 1
    drop_everything(engine)
    cid, sid, oid = new_id(), new_id(), new_id()
    with engine.begin() as conn:
        upgrade(conn, core_head())
        upgrade(conn, _migration().down_revision)
        conn.execute(text(
            "INSERT INTO company (id, name, functional_currency, fiscal_year_start_month, created_at) "
            "VALUES (:id, 'Test Co', 'USD', 1, :now)"), {"id": cid, "now": NOW})
        conn.execute(text("INSERT INTO party (id, company_id, kind, name) VALUES (:id, :cid, 'supplier', 'Elm')"),
                     {"id": sid, "cid": cid})
        conn.execute(text(
            "INSERT INTO purchase_order (id, company_id, number, supplier_id, order_date, delivery_date, "
            "currency, untaxed, tax, total, status, created_at) "
            "VALUES (:id, :cid, 'PO-2026-00001', :sid, :od, :dd, 'USD', '300.00', '0.00', '300.00', "
            "'submitted', :now)"),
            {"id": oid, "cid": cid, "sid": sid, "od": date(2026, 11, 10), "dd": date(2026, 11, 20), "now": NOW})
        before = dict(conn.execute(text("SELECT * FROM purchase_order WHERE id = :id"), {"id": oid}).mappings().one())
    with engine.begin() as conn:
        upgrade(conn, "purchases@head")
    with engine.connect() as conn:
        after = dict(conn.execute(text("SELECT * FROM purchase_order WHERE id = :id"), {"id": oid}).mappings().one())
    assert after.pop("import_ref") is None
    assert after == before
    with pytest.raises(NotImplementedError):
        _migration().downgrade()
