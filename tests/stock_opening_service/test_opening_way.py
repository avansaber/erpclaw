"""Opening stock enters one way: by hand or from a file, never both in one move."""
from __future__ import annotations

from decimal import Decimal

import pytest

from erpclaw_core import approvals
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
    setup.stocked(engine, cid, ["Copper Wire", "Motor Housing Unit"])
    return cid


def hand_stock(engine, cid):
    card = approvals.propose(engine, REGISTRY.contracts["record_opening_stock"],
                             {"lines": [{"item": "Motor Housing Unit", "warehouse": "Main Warehouse",
                                         "quantity": "10", "rate": "66.00"}]}, company_id=cid)
    assert card.status == "card", (card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    return out


def test_file_after_hand_stock_refuses(engine, books):
    hand_stock(engine, books)
    with pytest.raises(Refusal) as caught:
        setup.preview_lines(engine, books, [{"item": "Copper Wire", "warehouse": "Main Warehouse",
                                             "quantity": "5", "rate": "66.00"}])
    assert caught.value.code == "open_items_by_opening"
    assert "already holds stock" in caught.value.message


def test_hand_stock_after_file_refuses(engine, books):
    out = setup.run_caller(engine, books, [{"item": "Copper Wire", "warehouse": "Main Warehouse",
                                            "quantity": "100", "rate": "15.00"}])
    assert out.status == "committed", out.text
    with pytest.raises(Refusal) as caught:
        approvals.propose(engine, REGISTRY.contracts["record_opening_stock"],
                          {"lines": [{"item": "Motor Housing Unit", "warehouse": "Main Warehouse",
                                      "quantity": "1", "rate": "10.00"}]}, company_id=books)
    assert caught.value.code == "open_items_by_import"
    assert "came from a file" in caught.value.message


def test_hand_position_after_file_refuses(engine, books):
    out = setup.run_caller(engine, books, [{"item": "Copper Wire", "warehouse": "Main Warehouse",
                                            "quantity": "100", "rate": "15.00"}])
    assert out.status == "committed", out.text
    with pytest.raises(Refusal) as caught:
        approvals.propose(engine, REGISTRY.contracts["record_opening_position"],
                          {"stock_lines": [{"item": "Motor Housing Unit", "warehouse": "Main Warehouse",
                                            "quantity": "1", "rate": "10.00"}]}, company_id=books)
    assert caught.value.code == "open_items_by_import"
    assert "came from a file" in caught.value.message


def test_neither_way_yet_both_previews_work(engine, books):
    hand = approvals.propose(engine, REGISTRY.contracts["record_opening_stock"],
                             {"lines": [{"item": "Motor Housing Unit", "warehouse": "Main Warehouse",
                                         "quantity": "10", "rate": "66.00"}]}, company_id=books)
    assert hand.status == "card", (hand.status, hand.text)
    preview = setup.preview_lines(engine, books, [{"item": "Copper Wire", "warehouse": "Main Warehouse",
                                                  "quantity": "100", "rate": "15.00"}])
    assert preview["total"] == "1500.00"


def test_hand_position_stock_counts_as_hand(engine, monkeypatch):
    cid = setup.fresh_company(engine)
    install(monkeypatch, engine, caller.plugin())
    setup.add_clearing(engine, cid)
    setup.stocked(engine, cid, ["Copper Wire", "Motor Housing Unit"])
    card = approvals.propose(engine, REGISTRY.contracts["record_opening_position"],
                             {"stock_lines": [{"item": "Motor Housing Unit", "warehouse": "Main Warehouse",
                                               "quantity": "10", "rate": "66.00"}]}, company_id=cid)
    assert card.status == "card", (card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    with pytest.raises(Refusal) as caught:
        setup.preview_lines(engine, cid, [{"item": "Copper Wire", "warehouse": "Main Warehouse",
                                           "quantity": "5", "rate": "66.00"}])
    assert caught.value.code == "open_items_by_opening"
