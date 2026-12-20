"""The runtime login appends to the move-in tables but changes nothing there."""
from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError

import erpclaw_move_in.tables as t
from erpclaw_core import models as m
from erpclaw_core.common import new_id, now
from erpclaw_core.db import make_engine


@pytest.fixture
def rt(engine, runtime_login):
    eng = make_engine(runtime_login)
    yield eng
    eng.dispose()


def _company_id(engine):
    with engine.connect() as conn:
        return conn.execute(select(m.company.c.id).order_by(m.company.c.id).limit(1)).scalar_one()


@pytest.mark.postgres_only("roles and grants")
def test_the_runtime_login_inserts_but_neither_updates_nor_deletes(engine, rt):
    cid = _company_id(engine)
    bid, rid, sid = new_id(), new_id(), new_id()
    with rt.begin() as conn:
        conn.execute(t.batch.insert().values(
            id=bid, company_id=cid, number=1, kind="customers", file_name="customers.csv",
            file_sha256="c" * 64, source="spreadsheet", row_count=1, object_count=1,
            batch_date=date(2026, 1, 1), created_by="owner", created_at=now()))
        conn.execute(t.batch_row.insert().values(
            id=rid, company_id=cid, batch_id=bid, row_no=2, label="Harborlight"))
        conn.execute(t.signoff.insert().values(
            id=sid, company_id=cid, signed_on=date(2026, 1, 1), moved="0.00",
            created_by="owner", created_at=now()))
    with engine.connect() as conn:
        assert conn.execute(select(t.batch.c.kind).where(t.batch.c.id == bid)).scalar_one() == "customers"
        assert conn.execute(select(t.batch_row.c.label).where(t.batch_row.c.id == rid)).scalar_one()
        assert conn.execute(select(t.signoff.c.moved).where(t.signoff.c.id == sid)).scalar_one() == "0.00"
    refused = [
        t.batch.update().where(t.batch.c.id == bid).values(file_name="renamed.csv"),
        t.batch.delete().where(t.batch.c.id == bid),
        t.batch_row.update().where(t.batch_row.c.id == rid).values(label="renamed"),
        t.batch_row.delete().where(t.batch_row.c.id == rid),
        t.signoff.update().where(t.signoff.c.id == sid).values(moved="1.00"),
        t.signoff.delete().where(t.signoff.c.id == sid),
    ]
    for stmt in refused:
        with pytest.raises(DBAPIError, match="permission denied"):
            with rt.begin() as conn:
                conn.execute(stmt)
    with engine.connect() as conn:
        assert conn.execute(select(t.batch.c.file_name).where(t.batch.c.id == bid)).scalar_one()
        assert conn.execute(select(t.batch_row.c.id).where(t.batch_row.c.id == rid)).scalar_one()
        assert conn.execute(select(t.signoff.c.id).where(t.signoff.c.id == sid)).scalar_one()
