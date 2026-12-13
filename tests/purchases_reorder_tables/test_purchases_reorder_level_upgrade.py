"""Books upgrade through the reorder level revision: empty books gain the table, books
with bills and orders keep every value and gain it empty."""
from __future__ import annotations

import importlib.util
from datetime import date, datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import inspect, text

from conftest import drop_everything
from erpclaw_core.common import new_id
from erpclaw_core.migrate import applied_revisions, branch_scripts, core_head, upgrade
from erpclaw_core.plugins import REGISTRY, load_plugins

NOW = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)


def _scripts():
    load_plugins()
    return branch_scripts(REGISTRY.plugins["purchases"].migrations)


def _migration():
    import erpclaw_purchases

    path = Path(erpclaw_purchases.__file__).parent / "migrations/versions/purchases_0006_reorder_levels.py"
    spec = importlib.util.spec_from_file_location("purchases_0006_module", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_revision_follows_the_orders_revision_on_one_head():
    scripts = _scripts()
    assert len([s for s in scripts if s.is_head]) == 1
    rev = next(s for s in scripts if s.revision == "purchases_0006")
    assert rev.down_revision == "purchases_0005"
    assert _migration().creates == ("purchase_reorder_level",)


def test_empty_books_gain_the_table(engine):
    drop_everything(engine)
    with engine.begin() as conn:
        upgrade(conn, core_head())
        upgrade(conn, "purchases_0005")
    names = set(inspect(engine).get_table_names())
    assert "purchase_reorder_level" not in names
    with engine.begin() as conn:
        upgrade(conn, "purchases_0006")
    with engine.connect() as conn:
        assert "purchases_0006" in applied_revisions(conn)
        cols = {c["name"]: c for c in inspect(conn).get_columns("purchase_reorder_level")}
        assert set(cols) == {"id", "company_id", "item_id", "warehouse_id", "level", "reorder_qty",
                             "max_qty", "multiple", "demand_days", "demand_factor", "supplier_id",
                             "operation_key", "created_by", "created_at"}
        assert cols["id"]["nullable"] is False and cols["company_id"]["nullable"] is False
        assert cols["item_id"]["nullable"] is False and cols["warehouse_id"]["nullable"] is False
        assert cols["level"]["nullable"] is False and cols["reorder_qty"]["nullable"] is False
        assert cols["max_qty"]["nullable"] and cols["multiple"]["nullable"]
        assert cols["demand_days"]["nullable"] and cols["supplier_id"]["nullable"]
        assert cols["demand_factor"]["nullable"] is False and cols["demand_factor"]["default"] is not None
        assert cols["operation_key"]["nullable"] is False and cols["created_by"]["nullable"] is False
        assert cols["created_at"]["nullable"] is False
        uniques = {tuple(sorted(u["column_names"])) for u in
                   inspect(conn).get_unique_constraints("purchase_reorder_level")}
        assert tuple(sorted(("company_id", "id"))) in uniques
        assert tuple(sorted(("company_id", "item_id", "warehouse_id"))) in uniques
        assert ("operation_key",) in uniques
        fks = {(fk["name"], tuple(fk["constrained_columns"])) for fk in
               inspect(conn).get_foreign_keys("purchase_reorder_level")}
        assert ("fk_purchase_reorder_level_item", ("company_id", "item_id")) in fks
        assert ("fk_purchase_reorder_level_supplier", ("company_id", "supplier_id")) in fks
        assert conn.execute(text("SELECT COUNT(*) FROM purchase_reorder_level")).scalar_one() == 0


def _minimal_company(conn, cid: str) -> None:
    conn.execute(text(
        "INSERT INTO company (id, name, functional_currency, fiscal_year_start_month, created_at) "
        "VALUES (:id, 'Test Co', 'USD', 1, :now)"), {"id": cid, "now": NOW})


def _supplier(conn, cid: str, sid: str) -> None:
    conn.execute(text(
        "INSERT INTO party (id, company_id, kind, name) VALUES (:id, :cid, 'supplier', 'Elm')"),
        {"id": sid, "cid": cid})


def _item(conn, cid: str, iid: str) -> None:
    conn.execute(text(
        "INSERT INTO item (id, company_id, name, unit, standard_rate) "
        "VALUES (:id, :cid, 'Copper Wire', 'unit', '28.00')"), {"id": iid, "cid": cid})


def _bill(conn, cid: str, sid: str, bid: str) -> None:
    conn.execute(text(
        "INSERT INTO purchase_bill (id, company_id, number, supplier_id, bill_date, due_date, currency, "
        "total, status, created_at, functional_currency, functional_total) "
        "VALUES (:id, :cid, 'BILL-2026-00001', :sid, :bd, :dd, 'USD', '250.00', 'draft', :now, "
        "'USD', '250.00')"),
        {"id": bid, "cid": cid, "sid": sid, "bd": date(2026, 11, 10), "dd": date(2026, 11, 20),
         "now": NOW})


def _order(conn, cid: str, sid: str, oid: str) -> None:
    conn.execute(text(
        "INSERT INTO purchase_order (id, company_id, number, supplier_id, order_date, delivery_date, "
        "currency, untaxed, tax, total, status, created_at) "
        "VALUES (:id, :cid, 'PO-2026-00001', :sid, :od, :dd, 'USD', '300.00', '0.00', '300.00', "
        "'submitted', :now)"),
        {"id": oid, "cid": cid, "sid": sid, "od": date(2026, 11, 10), "dd": date(2026, 11, 20),
         "now": NOW})


def test_books_with_bills_and_orders_keep_everything_and_gain_an_empty_table(engine):
    drop_everything(engine)
    cid, sid, iid, bid, oid = (new_id(), new_id(), new_id(), new_id(), new_id())
    with engine.begin() as conn:
        upgrade(conn, core_head())
        upgrade(conn, "purchases_0005")
        _minimal_company(conn, cid)
        _supplier(conn, cid, sid)
        _item(conn, cid, iid)
        _bill(conn, cid, sid, bid)
        _order(conn, cid, sid, oid)
        before_bill = dict(conn.execute(text(
            "SELECT * FROM purchase_bill WHERE id = :id"), {"id": bid}).mappings().one())
        before_order = dict(conn.execute(text(
            "SELECT * FROM purchase_order WHERE id = :id"), {"id": oid}).mappings().one())
    with engine.begin() as conn:
        upgrade(conn, "purchases@head")
    with engine.connect() as conn:
        after_bill = dict(conn.execute(text(
            "SELECT * FROM purchase_bill WHERE id = :id"), {"id": bid}).mappings().one())
        after_order = dict(conn.execute(text(
            "SELECT * FROM purchase_order WHERE id = :id"), {"id": oid}).mappings().one())
    # The bill gains the bill it corrects (empty on a bill made before it); every older column is kept.
    assert {k: after_bill[k] for k in before_bill} == before_bill
    assert set(after_bill) - set(before_bill) == {"corrects_bill_id"} and after_bill["corrects_bill_id"] is None
    # The upgrade adds the order's import reference (empty on an order made before it); every older column is kept.
    assert {k: after_order[k] for k in before_order} == before_order
    assert set(after_order) - set(before_order) == {"import_ref"} and after_order["import_ref"] is None
    with engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM purchase_reorder_level")).scalar_one() == 0


def test_the_downgrade_is_refused():
    with pytest.raises(NotImplementedError):
        _migration().downgrade()
