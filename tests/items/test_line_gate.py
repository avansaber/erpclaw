"""A blocked or discontinued item is refused on new sell and buy lines."""
import sys

import pytest

sys.path.insert(0, "tests")

from bookdiff import changes, snapshot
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


def _set_status(engine, item, status):
    _run(engine, "change_item", {"item": item, "status": status})


def test_blocked_for_sale_refuses_sell_lines(engine):
    _stock_item(engine, "Sale Gate Valve")
    _run(engine, "add_supplier", {"name": "Copperline Metals"})
    _receive(engine, "Copperline Metals", "Sale Gate Valve")
    number = _run(engine, "create_estimate",
                  {"customer": "Acme Corporation",
                   "items": [{"item": "Sale Gate Valve", "quantity": "1"}]}).data["number"]
    _set_status(engine, "Sale Gate Valve", "blocked_sale")
    words = "Sale Gate Valve is blocked for sale."
    with pytest.raises(Refusal) as exc:
        propose(engine, "create_invoice",
                {"customer": "Acme Corporation",
                 "items": [{"item": "Sale Gate Valve", "quantity": "2"}]})
    assert exc.value.code == "item_blocked"
    assert exc.value.message == words
    assert exc.value.data["field"] == "items.0.item"
    with pytest.raises(Refusal) as exc:
        propose(engine, "create_sales_order",
                {"customer": "Acme Corporation",
                 "items": [{"item": "Sale Gate Valve", "quantity": "2"}],
                 "delivery_date": "2026-11-20"})
    assert exc.value.code == "item_blocked"
    assert exc.value.message == words
    assert exc.value.data["field"] == "items.0.item"
    with pytest.raises(Refusal) as exc:
        propose(engine, "create_estimate",
                {"customer": "Acme Corporation",
                 "items": [{"item": "Sale Gate Valve", "quantity": "1"}]})
    assert exc.value.code == "item_blocked"
    assert exc.value.message == words
    assert exc.value.data["field"] == "items.0.item"
    with pytest.raises(Refusal) as exc:
        propose(engine, "change_estimate",
                {"estimate": number, "items": [{"item": "Sale Gate Valve", "quantity": "1"}]})
    assert exc.value.code == "item_blocked"
    assert exc.value.message == words
    assert exc.value.data["field"] == "items.0.item"


def test_blocked_for_sale_still_buys_and_sells_again_when_active(engine):
    _stock_item(engine, "Sale Gate Valve")
    _run(engine, "add_supplier", {"name": "Copperline Metals"})
    _receive(engine, "Copperline Metals", "Sale Gate Valve")
    _set_status(engine, "Sale Gate Valve", "blocked_sale")
    out = _receive(engine, "Copperline Metals", "Sale Gate Valve", quantity="4")
    assert out.data["number"].startswith("GR-"), out.data
    _set_status(engine, "Sale Gate Valve", "active")
    posted = _run(engine, "create_invoice",
                  {"customer": "Acme Corporation",
                   "items": [{"item": "Sale Gate Valve", "quantity": "2"}]})
    assert posted.data["number"].startswith("INV-"), posted.data


def test_blocked_for_buying_refuses_receipt_but_sells(engine):
    _stock_item(engine, "Buy Gate Valve")
    _run(engine, "add_supplier", {"name": "Copperline Metals"})
    _receive(engine, "Copperline Metals", "Buy Gate Valve")
    _set_status(engine, "Buy Gate Valve", "blocked_buy")
    with pytest.raises(Refusal) as exc:
        propose(engine, "record_goods_received",
                {"supplier": "Copperline Metals", "settlement": "still_owed",
                 "lines": [{"item": "Buy Gate Valve", "quantity": "3", "rate": "20.00"}]})
    assert exc.value.code == "item_blocked"
    assert exc.value.message == "Buy Gate Valve is blocked for buying."
    assert exc.value.data["field"] == "lines.0.item"
    posted = _run(engine, "create_invoice",
                  {"customer": "Acme Corporation",
                   "items": [{"item": "Buy Gate Valve", "quantity": "2"}]})
    assert posted.data["number"].startswith("INV-"), posted.data


def test_discontinued_names_replacement_on_both_sides(engine):
    _stock_item(engine, "Gate Pump Plus", code="GP-200")
    _stock_item(engine, "Gate Pump", code="GP-100")
    _run(engine, "add_supplier", {"name": "Copperline Metals"})
    _receive(engine, "Copperline Metals", "Gate Pump")
    _run(engine, "change_item", {"item": "Gate Pump", "replaced_by": "Gate Pump Plus"})
    words = "GP-100 is discontinued. It is replaced by GP-200."
    with pytest.raises(Refusal) as exc:
        propose(engine, "create_invoice",
                {"customer": "Acme Corporation", "items": [{"item": "Gate Pump", "quantity": "2"}]})
    assert exc.value.code == "item_blocked"
    assert exc.value.message == words
    assert exc.value.options == ["GP-200"]
    assert exc.value.data["field"] == "items.0.item"
    assert exc.value.data["choices"] == [{"label": "GP-200", "ref": "Gate Pump Plus"}]
    with pytest.raises(Refusal) as exc:
        propose(engine, "record_goods_received",
                {"supplier": "Copperline Metals", "settlement": "still_owed",
                 "lines": [{"item": "Gate Pump", "quantity": "3", "rate": "20.00"}]})
    assert exc.value.code == "item_blocked"
    assert exc.value.message == words
    assert exc.value.options == ["GP-200"]
    assert exc.value.data["field"] == "lines.0.item"
    assert exc.value.data["choices"] == [{"label": "GP-200", "ref": "Gate Pump Plus"}]


def test_refused_line_writes_nothing(engine):
    _stock_item(engine, "Counted Valve")
    _run(engine, "add_supplier", {"name": "Copperline Metals"})
    _receive(engine, "Copperline Metals", "Counted Valve")
    _set_status(engine, "Counted Valve", "blocked_sale")
    before = snapshot(engine)
    with pytest.raises(Refusal) as exc:
        propose(engine, "create_invoice",
                {"customer": "Acme Corporation", "items": [{"item": "Counted Valve", "quantity": "2"}]})
    assert exc.value.code == "item_blocked"
    assert changes(before, snapshot(engine)) == {}
    _set_status(engine, "Counted Valve", "blocked_buy")
    before = snapshot(engine)
    with pytest.raises(Refusal) as exc:
        propose(engine, "record_goods_received",
                {"supplier": "Copperline Metals", "settlement": "still_owed",
                 "lines": [{"item": "Counted Valve", "quantity": "3", "rate": "20.00"}]})
    assert exc.value.code == "item_blocked"
    assert changes(before, snapshot(engine)) == {}
