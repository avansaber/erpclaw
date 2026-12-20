"""Opening stock carries no lot: a lot-tracked item is refused in each of the three ways."""
from __future__ import annotations

from decimal import Decimal

import pytest

from erpclaw_core import approvals, masters
from erpclaw_core.common import Refusal
from erpclaw_core.plugins import REGISTRY

import opening_caller as caller
import opening_setup as setup
from service_plugins import install
from conftest import file_books

from erpclaw_core.db import create_all



@pytest.fixture
def books(engine, monkeypatch):
    engine = file_books(engine)
    create_all(engine)
    cid = setup.fresh_company(engine)
    install(monkeypatch, engine, caller.plugin())
    setup.add_clearing(engine, cid)
    setup.stocked(engine, cid, ["Copper Wire"])
    real_find = masters.find_item

    def find_with_lot(ctx, said):
        item = real_find(ctx, said)
        if item["name"] == "Copper Wire":
            item = {**item, "lot_tracked": True}
        return item

    monkeypatch.setattr(masters, "find_item", find_with_lot)
    return cid


def test_hand_stock_with_lot_refuses(engine, books):
    with pytest.raises(Refusal) as caught:
        approvals.propose(engine, REGISTRY.contracts["record_opening_stock"],
                          {"lines": [{"item": "Copper Wire", "warehouse": "Main Warehouse",
                                      "quantity": "10", "rate": "15.00"}]}, company_id=books)
    assert caught.value.code == "opening_stock_lot"
    assert caught.value.message == ("Copper Wire is tracked by lot, and an opening stock balance takes no lot. "
                                    "Receive it with its lots instead.")


def test_hand_position_with_lot_refuses(engine, books):
    with pytest.raises(Refusal) as caught:
        approvals.propose(engine, REGISTRY.contracts["record_opening_position"],
                          {"stock_lines": [{"item": "Copper Wire", "warehouse": "Main Warehouse",
                                            "quantity": "10", "rate": "15.00"}]}, company_id=books)
    assert caught.value.code == "opening_stock_lot"
    assert "tracked by lot" in caught.value.message


def test_file_with_lot_refuses_with_its_row(engine, books):
    with pytest.raises(Refusal) as caught:
        setup.preview_lines(engine, books, [{"item": "Copper Wire", "warehouse": "Main Warehouse",
                                             "quantity": "10", "rate": "15.00"}])
    assert caught.value.code == "opening_stock_lot"
    assert caught.value.data["line"] == 1
    assert "tracked by lot" in caught.value.message


def test_untracked_item_still_works(engine, monkeypatch):
    cid = setup.fresh_company(engine)
    install(monkeypatch, engine, caller.plugin())
    setup.add_clearing(engine, cid)
    setup.stocked(engine, cid, ["Copper Wire"])
    out = setup.run_caller(engine, cid, [{"item": "Copper Wire", "warehouse": "Main Warehouse",
                                          "quantity": "10", "rate": "15.00"}])
    assert out.status == "committed", out.text
