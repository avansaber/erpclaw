"""The runtime login may change a pick list's status, which a cancel writes, and nothing else of it; it changes no
pick line. The cancel card runs as the runtime login end to end."""
from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError

from erpclaw_core import approvals
from erpclaw_core.db import make_engine
from erpclaw_core.plugins import REGISTRY
from erpclaw_warehouse import tables as t

from pick_books import fresh, order, pick


@pytest.fixture
def rt(engine, runtime_login):
    eng = make_engine(runtime_login)
    yield eng
    eng.dispose()


def _refused(conn, statement) -> None:
    with pytest.raises(DBAPIError, match="permission denied"):
        with conn.begin_nested():
            conn.execute(statement)


@pytest.mark.postgres_only("roles and grants")
def test_the_runtime_login_changes_only_the_status(engine, rt):
    b = fresh(engine)
    pick(b, order(b, "Acme Corporation", ("Widget", "30")))
    target = t.pick.c.company_id == b.company
    with rt.begin() as conn:
        _refused(conn, t.pick.update().where(target).values(picker="Jo"))
        _refused(conn, t.pick.update().where(target).values(order_number="SO-2026-00009"))
        _refused(conn, t.pick_line.update().where(t.pick_line.c.company_id == b.company).values(to_pick="1"))
        _refused(conn, t.pick.delete().where(target))
        conn.execute(t.pick.update().where(target).values(status="cancelled"))
        assert conn.execute(select(t.pick.c.status).where(target)).scalar_one() == "cancelled"


@pytest.mark.postgres_only("roles and grants")
def test_the_cancel_card_runs_as_the_runtime_login(engine, rt):
    b = fresh(engine)
    pick(b, order(b, "Acme Corporation", ("Widget", "30")))
    card = approvals.propose(rt, REGISTRY.contracts["cancel_pick_list"], {"pick": "PK-2026-00001"},
                             company_id=b.company)
    assert card.status == "card", card.text
    out = approvals.approve(rt, card.approval_id, card.digest)
    assert out.status == "committed", out.text
    with engine.connect() as conn:
        assert conn.execute(select(t.pick.c.status).where(t.pick.c.company_id == b.company)).scalar_one() == \
            "cancelled"
