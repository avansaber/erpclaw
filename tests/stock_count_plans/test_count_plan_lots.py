"""Lot lines on a count plan: one line for each lot held, by expiry, and the rest."""
import pytest

from erpclaw_core import approvals
from erpclaw_core import models as m
from erpclaw_core.plugins import REGISTRY

from count_plan_helpers import DAY, card_figures, opening, receive_lots, run, stocked


def _marked(engine, item, **marks):
    """The item's tracking marks with stock already on hand. The item card refuses that; older books hold it, and
    the plan still counts the untracked rest."""
    with engine.begin() as conn:
        conn.execute(m.item.update().where(m.item.c.name == item).values(**marks))


def _glass_jar(engine):
    run(engine, "add_item", {"name": "Glass Jar", "price": "8.00", "unit": "each", "kind": "stock",
                             "valuation_method": "fifo"})
    opening(engine, [{"item": "Glass Jar", "quantity": "20", "rate": "5.00"}])
    _marked(engine, "Glass Jar", lot_tracked=True, lot_required_on="receipt")
    receive_lots(engine, "Glass Jar", [("A-77", "2027-06-30", "100", "5.00"),
                                       ("B-12", "2027-03-31", "50", "5.00")])


def test_lot_lines_come_by_expiry_with_the_rest(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    stocked(engine)
    _glass_jar(engine)
    card = approvals.propose(engine, REGISTRY.contracts["plan_stock_count"], {"warehouse": "Main Warehouse"})
    assert card.status == "card", card.text
    assert [label for label, _ in card.card["lines"]] == [
        "Company", "Warehouse", "Date", "Glass Jar lot B-12", "Glass Jar lot A-77", "Glass Jar", "Total"]
    assert card_figures(card.card) == {
        "Company": [], "Warehouse": [], "Date": [],
        "Glass Jar lot B-12": ["50", "250.00"], "Glass Jar lot A-77": ["100", "500.00"],
        "Glass Jar": ["20", "100.00"], "Total": ["850.00"]}
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out.text
    assert out.text == "Planned the count of Main Warehouse: CP-2026-00001, 3 lines."


def test_serial_item_has_one_line(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    stocked(engine)
    run(engine, "add_item", {"name": "Pump", "price": "250.00", "unit": "each", "kind": "stock",
                             "valuation_method": "fifo"})
    opening(engine, [{"item": "Pump", "quantity": "3", "rate": "250.00"}])
    _marked(engine, "Pump", serial_tracked=True)
    card = approvals.propose(engine, REGISTRY.contracts["plan_stock_count"], {"warehouse": "Main Warehouse"})
    assert card.status == "card", card.text
    assert [label for label, _ in card.card["lines"]] == ["Company", "Warehouse", "Date", "Pump", "Total"]
    assert card_figures(card.card)["Pump"] == ["3", "750.00"]
