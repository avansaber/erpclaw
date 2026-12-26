"""The stock list after a receipt in another unit: bought by the pack, held as singles."""
from __future__ import annotations

from erpclaw_core import approvals
from erpclaw_core.plugins import REGISTRY
from stock_view_helpers import (amount_rows, company, figures_in_order, make_item, make_supplier, make_warehouse,
                                read_list_stock, receive)

DAY = "2026-10-20"


def _card(engine, cid, action, fields):
    card = approvals.propose(engine, REGISTRY.contracts[action], fields, company_id=cid)
    assert card.status == "card", card.text
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out.text
    return out


def test_receipt_in_packs_lists_singles_with_a_total(engine):
    cid = company(engine)
    make_warehouse(engine, cid, "Main Warehouse", default=True)
    make_item(engine, cid, "Nail", rate="0.05", method="fifo")
    make_supplier(engine, cid, "Elm Bearing Foundry")
    _card(engine, cid, "add_unit", {"name": "box", "category": "each", "factor": "1000"})
    _card(engine, cid, "set_item_units", {"item": "Nail", "purchase_unit": "box"})
    receive(engine, cid, "Elm Bearing Foundry",
            [{"item": "Nail", "quantity": "10", "rate": "30.00", "unit": "box"}],
            DAY, warehouse="Main Warehouse")
    out = read_list_stock(engine, cid, item="Nail")
    assert out.data == {"count": 1, "page": 1}
    assert amount_rows(out.amounts) == [
        ("on_hand", "Nail @ Main Warehouse", "10000"),
        ("reserved", "Nail @ Main Warehouse", "0"),
        ("available", "Nail @ Main Warehouse", "10000"),
        ("value", "Nail @ Main Warehouse", "300.00"),
        ("on_hand", "TOTAL", "10000"),
        ("value", "TOTAL", "300.00"),
        ("average_cost", "TOTAL", "0.03")]
    assert out.text.splitlines() == [
        "Nail (box = 1000 each) @ Main Warehouse: 10000 each on hand, 0 reserved, 10000 available, 300.00 USD",
        "TOTAL: 10000 each on hand, 300.00 USD. Cost of one on average: 0.03"]
    assert figures_in_order(out.text, out.amounts, "USD")
