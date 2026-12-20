"""Resolve a goods receipt by the stock voucher that recorded it."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from erpclaw_core import approvals, door
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import REGISTRY, call_service
from erpclaw_core.setup import create_company
from erpclaw_stock.tables import goods_received
from test_plugins import plug

CALLER = "receipt_reader"
SERVICE = "stock.receipt_of_voucher"
SUPPLIER = "Elm Bearing Foundry"
ITEM = "Bearings"


def _play(eng, owner, action, fields):
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted["data"]


@pytest.mark.postgres_only("more than one company in one books file")
def test_receipt_of_voucher_reads_the_receipt_header(base_books, monkeypatch):
    eng = base_books
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    owner = door.person(eng)
    monkeypatch.setitem(REGISTRY.plugins, CALLER, plug(CALLER, declare={"uses": [f"{SERVICE}?"]}))
    with eng.connect() as conn:
        company = company_ctx(conn).company_id

    for app in ("warehouse", "manufacturing", "stock"):
        _play(eng, owner, "switch_off_plugin", {"plugin": app})
    with eng.connect() as conn, pytest.raises(Refusal) as refused:
        call_service(company_ctx(conn), CALLER, SERVICE, {"voucher_id": "missing"})
    assert refused.value.code == "plugin_not_enabled"
    _play(eng, owner, "switch_on_plugin", {"plugin": "stock"})

    actions = [
        ("add_supplier", {"name": SUPPLIER}),
        ("add_item", {"name": ITEM, "kind": "stock", "price": "10.00"}),
        ("record_goods_received", {"supplier": SUPPLIER, "settlement": "still_owed",
                                   "lines": [{"item": ITEM, "quantity": "5", "rate": "10.00"}]}),
    ]
    for action, fields in actions:
        posted = _play(eng, owner, action, fields)
    issued = posted["number"]
    with eng.connect() as conn:
        header = conn.execute(select(goods_received).where(
            goods_received.c.company_id == company, goods_received.c.number == issued)).mappings().one()
        ctx = company_ctx(conn, company_id=company)
        assert call_service(ctx, CALLER, SERVICE, {"voucher_id": header.voucher_id}) == {"number": issued}
        assert REGISTRY.services[SERVICE].effect == "read"
        assert [row.effect for row in REGISTRY.plugins["stock"].manifest.services
                if row.name == "receipt_of_voucher"] == ["read"]

    other = create_company(eng, "Outside receipts")
    for action, fields in actions:
        card = approvals.propose(eng, REGISTRY.contracts[action], fields, company_id=other)
        posted = approvals.approve(eng, card.approval_id, card.digest)
        assert posted.status == "committed", posted.text
    with eng.connect() as conn:
        foreign_voucher = conn.execute(select(goods_received.c.voucher_id).where(
            goods_received.c.company_id == other, goods_received.c.number == posted.data["number"])).scalar_one()
        ctx = company_ctx(conn, company_id=company)
        for voucher_id in (header.id, "missing", foreign_voucher, header.voucher_id + "\0", "\ud800"):
            assert call_service(ctx, CALLER, SERVICE, {"voucher_id": voucher_id}) == {"number": None}
        with pytest.raises(Refusal) as refused:
            call_service(ctx, CALLER, SERVICE, {"voucher_id": foreign_voucher, "company_id": other})
        assert refused.value.code == "service_input"
