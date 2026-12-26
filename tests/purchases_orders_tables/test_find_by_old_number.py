"""A purchase order is found by the number it had in earlier books, between its own number and its last digits.
Two orders with the same old number come back as choices."""
from __future__ import annotations

import pytest
from sqlalchemy import update

from erpclaw_core.common import Refusal, company_ctx
from erpclaw_purchases import order_tables as ot
from erpclaw_purchases.progress import find_order

import purchases_orders_helpers as helpers


def _find(engine, cid: str, said: str) -> dict:
    with engine.connect() as conn:
        return find_order(company_ctx(conn, company_id=cid), said)


def test_an_old_order_number_finds_the_order(engine):
    cid = helpers.company(engine)["id"]
    sid = helpers.supplier(engine)["id"]
    with engine.begin() as conn:
        conn.execute(ot.purchase_order.insert().values(
            **helpers.order_row(cid, sid, "PO-2026-00001", import_ref="OLD-77")))
        conn.execute(ot.purchase_order.insert().values(**helpers.order_row(cid, sid, "PO-2026-00002")))
    assert _find(engine, cid, " old-77 ")["number"] == "PO-2026-00001"
    assert _find(engine, cid, "po-2026-00002")["number"] == "PO-2026-00002"
    with engine.begin() as conn:
        conn.execute(ot.purchase_order.insert().values(
            **helpers.order_row(cid, sid, "PO-2026-00003", import_ref="OLD-77")))
    with pytest.raises(Refusal) as two:
        _find(engine, cid, "OLD-77")
    assert two.value.code == "order_unknown"
    assert "has the old number 'OLD-77'" in two.value.message
    assert {c["ref"] for c in two.value.data["choices"]} == {"PO-2026-00001", "PO-2026-00003"}
