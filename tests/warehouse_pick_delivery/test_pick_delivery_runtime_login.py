"""The confirm and the picked delivery run as the runtime login end to end: its grants cover the picked quantity,
the pick's status and delivery, the bin it lowers and the stock it issues; and it still may not change a line's
quantity to pick or the picker."""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy.exc import DBAPIError

from erpclaw_core import approvals
from erpclaw_core.db import make_engine, metadata
from erpclaw_core.plugins import REGISTRY
from pick_delivery_books import bin_stock, binned, order, pick, pick_row


@pytest.fixture
def rt(engine, runtime_login):
    eng = make_engine(runtime_login)
    yield eng
    eng.dispose()


def _approved(rt, b, contract: str, **fields):
    card = approvals.propose(rt, REGISTRY.contracts[contract], fields, company_id=b.company)
    assert card.status == "card", card.text
    out = approvals.approve(rt, card.approval_id, card.digest)
    assert out.status == "committed", out.text
    return out


@pytest.mark.postgres_only("roles and grants")
def test_the_confirm_and_the_picked_delivery_run_as_the_runtime_login(engine, rt):
    b = binned(engine)
    number = order(b, "Acme Corporation", ("Widget", "50"))
    pick(b, number)
    _approved(rt, b, "confirm_pick", pick="PK-2026-00001", short=[{"item": "Widget", "quantity": "5"}])
    assert pick_row(b, "PK-2026-00001")["picked"] == ["45"]
    out = _approved(rt, b, "deliver_order", order=number, pick="PK-2026-00001")
    assert out.data["number"] == "DN-2026-00001"
    row = pick_row(b, "PK-2026-00001")
    assert row["status"] == "done" and row["delivery_id"] is not None
    assert b.head("Widget", "Main Warehouse") == (Decimal(55), Decimal("660.00"))
    assert bin_stock(b) == [("bin_qty", "Main Warehouse | A-01 | Widget", "55")]

    line, head = metadata.tables["warehouse_pick_line"], metadata.tables["warehouse_pick"]
    with rt.begin() as conn:
        for statement in (line.update().where(line.c.company_id == b.company).values(to_pick="1"),
                          head.update().where(head.c.company_id == b.company).values(picker="Jo")):
            with pytest.raises(DBAPIError, match="permission denied"):
                with conn.begin_nested():
                    conn.execute(statement)
