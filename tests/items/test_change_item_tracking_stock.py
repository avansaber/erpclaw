"""A tracking mark is switched on only while the item holds no stock: change_item asks the stock plugin's on-hand
read and refuses serial_tracked or lot_tracked set to true while units are on hand, naming the quantity. With
nothing on hand, or with no stock plugin to ask, the switch goes through; switching a mark off is never refused."""
import pytest
from sqlalchemy import select

from erpclaw_core import approvals
from erpclaw_core import models as m
from erpclaw_core.common import Refusal
from erpclaw_core.plugins import REGISTRY, disable_plugin

MOVE_OUT = "Move or count the stock out first."


def _propose(engine, name, fields):
    return approvals.propose(engine, REGISTRY.contracts[name], fields)


def _run(engine, name, fields):
    card = _propose(engine, name, fields)
    assert card.status == "card", (name, card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (name, out.status, out.text)
    return out


def _pump(engine, on_hand: str | None = None):
    """Pump, goods kept in stock in Main Warehouse, with ``on_hand`` units brought in as opening stock."""
    _run(engine, "add_item", {"name": "Pump", "price": "250.00", "kind": "stock", "valuation_method": "fifo"})
    if on_hand is not None:
        _run(engine, "record_opening_stock", {"lines": [
            {"item": "Pump", "warehouse": "Main Warehouse", "quantity": on_hand, "rate": "100.00"}]})


def _marks(engine) -> dict:
    with engine.connect() as conn:
        row = conn.execute(select(m.item.c.serial_tracked, m.item.c.lot_tracked).where(
            m.item.c.name == "Pump")).mappings().one()
    return {"serial_tracked": row["serial_tracked"] is True, "lot_tracked": row["lot_tracked"] is True}


def _refused(engine, fields) -> Refusal:
    with pytest.raises(Refusal) as caught:
        _propose(engine, "change_item", {"item": "Pump", **fields})
    return caught.value


def test_serial_numbers_are_refused_with_five_on_hand(engine):
    _pump(engine, "5")
    refused = _refused(engine, {"serial_tracked": True})
    assert refused.code == "tracking_with_stock"
    assert refused.message == f"Pump has 5 on hand, so it cannot start tracking serial numbers. {MOVE_OUT}"
    assert refused.data == {"item": "Pump", "on_hand": "5"}
    assert _marks(engine) == {"serial_tracked": False, "lot_tracked": False}


def test_lots_are_refused_with_five_on_hand(engine):
    _pump(engine, "5")
    refused = _refused(engine, {"lot_tracked": True, "lot_required_on": "receipt"})
    assert refused.code == "tracking_with_stock"
    assert refused.message == f"Pump has 5 on hand, so it cannot start tracking lots. {MOVE_OUT}"
    assert _marks(engine) == {"serial_tracked": False, "lot_tracked": False}


def test_both_marks_at_once_are_named_together(engine):
    _pump(engine, "5")
    refused = _refused(engine, {"serial_tracked": True, "lot_tracked": True})
    assert refused.code == "tracking_with_stock"
    assert refused.message == f"Pump has 5 on hand, so it cannot start tracking serial numbers and lots. {MOVE_OUT}"


def test_the_quantity_is_the_sum_of_every_warehouse(engine):
    _pump(engine, "5")
    _run(engine, "add_warehouse", {"name": "Back Store"})
    _run(engine, "record_opening_stock", {"lines": [
        {"item": "Pump", "warehouse": "Back Store", "quantity": "2.5", "rate": "100.00"}]})
    refused = _refused(engine, {"serial_tracked": True})
    assert refused.message == f"Pump has 7.5 on hand, so it cannot start tracking serial numbers. {MOVE_OUT}"


@pytest.mark.parametrize("mark", ["serial_tracked", "lot_tracked"])
def test_with_nothing_ever_on_hand_the_mark_goes_on(engine, mark):
    _pump(engine)
    card = _propose(engine, "change_item", {"item": "Pump", mark: True})
    assert card.status == "card", card.text
    assert approvals.approve(engine, card.approval_id, card.digest).status == "committed"
    assert _marks(engine)[mark] is True


def test_with_the_stock_written_off_to_nothing_the_mark_goes_on(engine):
    _pump(engine, "5")
    _run(engine, "write_off_stock", {"item": "Pump", "quantity": "5", "warehouse": "Main Warehouse"})
    _run(engine, "change_item", {"item": "Pump", "serial_tracked": True})
    assert _marks(engine)["serial_tracked"] is True


def test_stock_that_comes_in_after_the_card_refuses_its_commit(engine):
    _pump(engine)
    card = _propose(engine, "change_item", {"item": "Pump", "serial_tracked": True})
    assert card.status == "card", card.text
    _run(engine, "record_opening_stock", {"lines": [
        {"item": "Pump", "warehouse": "Main Warehouse", "quantity": "5", "rate": "100.00"}]})
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status != "committed"
    assert "Pump has 5 on hand, so it cannot start tracking serial numbers." in out.text
    assert _marks(engine)["serial_tracked"] is False


def test_with_the_stock_plugin_switched_off_the_mark_goes_on(engine):
    _pump(engine, "5")
    with engine.begin() as conn:
        disable_plugin(conn, "warehouse")  # both depend on stock, so they go off first
        disable_plugin(conn, "manufacturing")
        disable_plugin(conn, "stock")
    _run(engine, "change_item", {"item": "Pump", "serial_tracked": True})
    assert _marks(engine)["serial_tracked"] is True


def test_with_no_stock_plugin_loaded_the_mark_goes_on(engine, monkeypatch):
    _pump(engine, "5")
    monkeypatch.delitem(REGISTRY.services, "stock.stock_on_hand")
    _run(engine, "change_item", {"item": "Pump", "lot_tracked": True})
    assert _marks(engine)["lot_tracked"] is True


def test_switching_a_mark_off_with_stock_on_hand_is_not_refused(engine):
    _pump(engine, "5")
    with engine.begin() as conn:  # the marks as books kept them before this check: set with stock on hand
        conn.execute(m.item.update().where(m.item.c.name == "Pump").values(serial_tracked=True, lot_tracked=True))
    _run(engine, "change_item", {"item": "Pump", "serial_tracked": False, "lot_tracked": False})
    assert _marks(engine) == {"serial_tracked": False, "lot_tracked": False}


def test_a_mark_already_on_is_not_refused_when_sent_again(engine):
    _pump(engine, "5")
    with engine.begin() as conn:
        conn.execute(m.item.update().where(m.item.c.name == "Pump").values(serial_tracked=True))
    card = _propose(engine, "change_item", {"item": "Pump", "serial_tracked": True, "code": "PMP-1"})
    assert card.status == "card", card.text
