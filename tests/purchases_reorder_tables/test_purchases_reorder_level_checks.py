"""The reorder level checks refuse bad rows and the keys refuse unknown rows."""
from __future__ import annotations

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from erpclaw_core.common import new_id
from erpclaw_core.db import Money, MoneyText
from erpclaw_purchases import MANIFEST
from erpclaw_purchases import reorder_tables as rt

import reorder_level_setup as setup


def _ids(engine):
    cid = setup.company(engine)["id"]
    sup = setup.supplier(engine)
    itm = setup.item(engine)
    return cid, sup["id"], itm["id"]


def test_a_valid_level_inserts_and_reads_back(engine):
    cid, sid, iid = _ids(engine)
    wid = new_id()
    row = setup.level_row(cid, iid, wid, supplier_id=sid, max_qty="100", multiple="25",
                          demand_days=30, demand_factor=150)
    with engine.begin() as conn:
        conn.execute(rt.purchase_reorder_level.insert().values(**row))
    with engine.connect() as conn:
        found = dict(conn.execute(select(rt.purchase_reorder_level).where(
            rt.purchase_reorder_level.c.id == row["id"])).mappings().one())
    assert found["level"] == "20" and found["reorder_qty"] == "50"
    assert (found["max_qty"], found["multiple"]) == ("100", "25")
    assert (found["demand_days"], found["demand_factor"]) == (30, 150)
    assert found["supplier_id"] == sid and found["warehouse_id"] == wid


def test_a_level_of_zero_is_allowed(engine):
    cid, _, iid = _ids(engine)
    row = setup.level_row(cid, iid, new_id(), level="0")
    with engine.begin() as conn:
        conn.execute(rt.purchase_reorder_level.insert().values(**row))


def test_an_order_quantity_of_zero_is_refused(engine):
    cid, _, iid = _ids(engine)
    bad = setup.level_row(cid, iid, new_id(), reorder_qty="0")
    with pytest.raises(DBAPIError, match="ck_purchase_reorder_level_reorder_qty_range"):
        with engine.begin() as conn:
            conn.execute(rt.purchase_reorder_level.insert().values(**bad))


def test_a_maximum_under_the_level_is_refused(engine):
    cid, _, iid = _ids(engine)
    bad = setup.level_row(cid, iid, new_id(), level="20", max_qty="10")
    with pytest.raises(DBAPIError, match="ck_purchase_reorder_level_max_qty_range"):
        with engine.begin() as conn:
            conn.execute(rt.purchase_reorder_level.insert().values(**bad))


def test_a_maximum_at_the_level_is_allowed(engine):
    cid, _, iid = _ids(engine)
    row = setup.level_row(cid, iid, new_id(), level="20", max_qty="20")
    with engine.begin() as conn:
        conn.execute(rt.purchase_reorder_level.insert().values(**row))


def test_a_second_level_for_one_pair_is_refused(engine):
    cid, _, iid = _ids(engine)
    wid = new_id()
    first = setup.level_row(cid, iid, wid)
    second = setup.level_row(cid, iid, wid)
    with engine.begin() as conn:
        conn.execute(rt.purchase_reorder_level.insert().values(**first))
    with pytest.raises(DBAPIError, match="(?:uq_purchase_reorder_level_pair|UNIQUE constraint failed)"):
        with engine.begin() as conn:
            conn.execute(rt.purchase_reorder_level.insert().values(**second))


def test_zero_demand_days_are_refused(engine):
    cid, _, iid = _ids(engine)
    bad = setup.level_row(cid, iid, new_id(), demand_days=0)
    with pytest.raises(DBAPIError, match="ck_purchase_reorder_level_demand_days"):
        with engine.begin() as conn:
            conn.execute(rt.purchase_reorder_level.insert().values(**bad))


def test_367_demand_days_are_refused(engine):
    cid, _, iid = _ids(engine)
    bad = setup.level_row(cid, iid, new_id(), demand_days=367)
    with pytest.raises(DBAPIError, match="ck_purchase_reorder_level_demand_days"):
        with engine.begin() as conn:
            conn.execute(rt.purchase_reorder_level.insert().values(**bad))


def test_a_full_year_of_demand_days_is_allowed(engine):
    cid, _, iid = _ids(engine)
    row = setup.level_row(cid, iid, new_id(), demand_days=366)
    with engine.begin() as conn:
        conn.execute(rt.purchase_reorder_level.insert().values(**row))


def test_a_multiple_of_zero_is_refused(engine):
    cid, _, iid = _ids(engine)
    bad = setup.level_row(cid, iid, new_id(), multiple="0")
    with pytest.raises(DBAPIError, match="ck_purchase_reorder_level_multiple_range"):
        with engine.begin() as conn:
            conn.execute(rt.purchase_reorder_level.insert().values(**bad))


def test_a_factor_of_zero_is_refused(engine):
    cid, _, iid = _ids(engine)
    bad = setup.level_row(cid, iid, new_id(), demand_factor=0)
    with pytest.raises(DBAPIError, match="ck_purchase_reorder_level_demand_factor"):
        with engine.begin() as conn:
            conn.execute(rt.purchase_reorder_level.insert().values(**bad))


def test_a_level_with_trailing_zeros_is_refused(engine):
    cid, _, iid = _ids(engine)
    bad = setup.level_row(cid, iid, new_id(), level="10.00")
    with pytest.raises(DBAPIError, match="ck_purchase_reorder_level_level_shape"):
        with engine.begin() as conn:
            conn.execute(rt.purchase_reorder_level.insert().values(**bad))


def test_an_unknown_item_is_refused(engine):
    cid, _, _ = _ids(engine)
    bad = setup.level_row(cid, new_id(), new_id())
    with pytest.raises(DBAPIError, match="(?:fk_purchase_reorder_level_item|FOREIGN KEY constraint failed)"):
        with engine.begin() as conn:
            conn.execute(rt.purchase_reorder_level.insert().values(**bad))


def test_an_unknown_supplier_is_refused(engine):
    cid, _, iid = _ids(engine)
    bad = setup.level_row(cid, iid, new_id(), supplier_id=new_id())
    with pytest.raises(DBAPIError, match="(?:fk_purchase_reorder_level_supplier|FOREIGN KEY constraint failed)"):
        with engine.begin() as conn:
            conn.execute(rt.purchase_reorder_level.insert().values(**bad))


def test_a_second_use_of_one_operation_key_is_refused(engine):
    cid, _, iid = _ids(engine)
    key = new_id()
    first = setup.level_row(cid, iid, new_id(), operation_key=key)
    second = setup.level_row(cid, iid, new_id(), operation_key=key)
    with engine.begin() as conn:
        conn.execute(rt.purchase_reorder_level.insert().values(**first))
    with pytest.raises(DBAPIError, match="(?:uq_purchase_reorder_level_operation_key|UNIQUE constraint failed)"):
        with engine.begin() as conn:
            conn.execute(rt.purchase_reorder_level.insert().values(**second))


def test_the_factor_defaults_to_100(engine):
    cid, _, iid = _ids(engine)
    row = setup.level_row(cid, iid, new_id())
    del row["demand_factor"]
    with engine.begin() as conn:
        conn.execute(rt.purchase_reorder_level.insert().values(**row))
    with engine.connect() as conn:
        found = conn.execute(select(rt.purchase_reorder_level.c.demand_factor).where(
            rt.purchase_reorder_level.c.id == row["id"])).scalar_one()
    assert found == 100


@pytest.mark.postgres_only("database triggers")
def test_an_update_is_refused(engine):
    cid, _, iid = _ids(engine)
    row = setup.level_row(cid, iid, new_id())
    with engine.begin() as conn:
        conn.execute(rt.purchase_reorder_level.insert().values(**row))
    with pytest.raises(DBAPIError, match="purchase_reorder_level"):
        with engine.begin() as conn:
            conn.execute(rt.purchase_reorder_level.update().where(
                rt.purchase_reorder_level.c.id == row["id"]).values(level="30"))


@pytest.mark.postgres_only("database triggers")
def test_a_delete_is_refused(engine):
    cid, _, iid = _ids(engine)
    row = setup.level_row(cid, iid, new_id())
    with engine.begin() as conn:
        conn.execute(rt.purchase_reorder_level.insert().values(**row))
    with pytest.raises(DBAPIError, match="purchase_reorder_level"):
        with engine.begin() as conn:
            conn.execute(rt.purchase_reorder_level.delete().where(
                rt.purchase_reorder_level.c.id == row["id"]))


def test_a_truncate_is_refused(engine):
    with pytest.raises(DBAPIError, match="purchase_reorder_level"):
        with engine.begin() as conn:
            conn.execute(text("TRUNCATE purchase_reorder_level"))


def test_the_level_holds_no_money_column():
    for column in rt.purchase_reorder_level.columns:
        assert not isinstance(column.type, (Money, MoneyText)), column.name


def test_the_plugin_owns_the_table():
    assert "purchase_reorder_level" in MANIFEST.owned_tables
