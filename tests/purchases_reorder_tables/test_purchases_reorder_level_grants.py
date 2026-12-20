"""The runtime login inserts a reorder level and changes nothing."""
from __future__ import annotations

import pytest
from sqlalchemy.exc import DBAPIError

from erpclaw_core.common import new_id
from erpclaw_core.db import make_engine
from erpclaw_purchases import reorder_tables as levels

import reorder_level_setup as setup


@pytest.fixture
def rt(engine, runtime_login):
    eng = make_engine(runtime_login)
    try:
        yield eng
    finally:
        eng.dispose()


@pytest.mark.postgres_only("roles and grants")
def test_runtime_insert_and_no_update_or_delete(engine, rt):
    cid = setup.company(engine)["id"]
    iid = setup.item(engine)["id"]
    row = setup.level_row(cid, iid, new_id())
    with rt.begin() as conn:
        conn.execute(levels.purchase_reorder_level.insert().values(**row))
    with pytest.raises(DBAPIError, match="permission denied"):
        with rt.begin() as conn:
            conn.execute(levels.purchase_reorder_level.update().where(
                levels.purchase_reorder_level.c.id == row["id"]).values(level="30"))
    with pytest.raises(DBAPIError, match="permission denied"):
        with rt.begin() as conn:
            conn.execute(levels.purchase_reorder_level.delete().where(
                levels.purchase_reorder_level.c.id == row["id"]))
