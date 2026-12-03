"""The cancel through the runtime login: its grants cover the cancel's own columns, so the order moves to
cancelled with its day, as it does for the owner."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from erpclaw_core import approvals
from erpclaw_core.db import make_engine
from erpclaw_core.plugins import REGISTRY
from erpclaw_sales import tables as t

from cancel_books import CANCEL


@pytest.fixture
def rt(engine, runtime_login):
    """An engine connected as the runtime login."""
    eng = make_engine(runtime_login)
    yield eng
    eng.dispose()


def _approved(eng, action, fields):
    card = approvals.propose(eng, REGISTRY.contracts[action], fields)
    assert card.status == "card", card.text
    out = approvals.approve(eng, card.approval_id, card.digest)
    assert out.status == "committed", out.text
    return out


def test_the_runtime_login_cancels_an_order(engine, rt):
    taken = _approved(rt, "create_sales_order", {"customer": "Hooli",
                                                 "items": [{"item": "Copper Wire", "quantity": "2"}],
                                                 "delivery_date": "2026-11-30"})
    number = taken.data["number"]
    done = _approved(rt, CANCEL, {"order": number})
    assert done.data == {"number": number, "status": "cancelled"}
    with engine.connect() as conn:
        row = conn.execute(select(t.order.c.status, t.order.c.cancelled_at).where(
            t.order.c.number == number)).one()
    assert row.status == "cancelled"
    assert row.cancelled_at is not None
