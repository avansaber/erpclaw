"""History keeps posting after a block: delivery, an order invoice and a credit note."""
import sys

import pytest

sys.path.insert(0, "tests")

from erpclaw_core import approvals
from erpclaw_core.common import Refusal
from erpclaw_core.plugins import REGISTRY


def propose(engine, name, fields):
    return approvals.propose(engine, REGISTRY.contracts[name], fields)


def approve(engine, card):
    return approvals.approve(engine, card.approval_id, card.digest)


def _run(engine, name, fields):
    card = propose(engine, name, fields)
    assert card.status == "card", (name, card.status, card.text)
    out = approve(engine, card)
    assert out.status == "committed", (name, out.status, out.text)
    return out


def _stock_item(engine, name, code=None):
    fields = {"name": name, "price": "20.00", "kind": "stock", "valuation_method": "fifo"}
    if code is not None:
        fields["code"] = code
    _run(engine, "add_item", fields)


def _receive(engine, supplier, item, quantity="10"):
    return _run(engine, "record_goods_received",
                {"supplier": supplier, "settlement": "still_owed",
                 "lines": [{"item": item, "quantity": quantity, "rate": "20.00"}]})


def test_estimate_made_before_discontinued_refuses_conversion(engine):
    _stock_item(engine, "Gate Pump Plus", code="GP-200")
    _stock_item(engine, "Gate Pump", code="GP-100")
    number = _run(engine, "create_estimate",
                  {"customer": "Acme Corporation",
                   "items": [{"item": "Gate Pump", "quantity": "1"}]}).data["number"]
    _run(engine, "change_item", {"item": "Gate Pump", "replaced_by": "Gate Pump Plus"})
    with pytest.raises(Refusal) as exc:
        propose(engine, "convert_estimate", {"estimate": number})
    assert exc.value.code == "item_blocked"
    assert exc.value.message == "GP-100 is discontinued. It is replaced by GP-200."
    assert exc.value.options == ["GP-200"]
    assert exc.value.data.get("field") is None


def test_order_made_before_block_delivers_and_bills(engine):
    _stock_item(engine, "Stored Valve")
    _run(engine, "add_supplier", {"name": "Copperline Metals"})
    _receive(engine, "Copperline Metals", "Stored Valve")
    order = _run(engine, "create_sales_order",
                 {"customer": "Acme Corporation",
                  "items": [{"item": "Stored Valve", "quantity": "6"}],
                  "delivery_date": "2026-11-20"}).data["number"]
    _run(engine, "change_item", {"item": "Stored Valve", "status": "blocked_all"})
    delivered = _run(engine, "deliver_order", {"order": order})
    assert delivered.data["order"] == order, delivered.data
    billed = _run(engine, "create_invoice", {"customer": "Acme Corporation", "order": order})
    assert billed.data["number"].startswith("INV-"), billed.data


def test_credit_note_on_blocked_item_posts(engine):
    _stock_item(engine, "Returned Valve")
    _run(engine, "add_supplier", {"name": "Copperline Metals"})
    _receive(engine, "Copperline Metals", "Returned Valve")
    number = _run(engine, "create_invoice",
                  {"customer": "Acme Corporation",
                   "items": [{"item": "Returned Valve", "quantity": "2"}]}).data["number"]
    _run(engine, "change_item", {"item": "Returned Valve", "status": "blocked_sale"})
    out = _run(engine, "create_credit_note",
               {"invoice": number, "items": [{"item": "Returned Valve", "quantity": "1"}]})
    assert out.data["number"].startswith("CN-"), out.data
