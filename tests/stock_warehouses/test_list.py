"""Listing warehouses, and the two-store story, through the real paths."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import approvals, db, door, setup
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import REGISTRY


def _propose(eng, name, args):
    card = approvals.propose(eng, REGISTRY.contracts[name], args)
    assert card.status == "card", (card.status, card.text)
    return card


def _approve(eng, card):
    out = approvals.approve(eng, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    return out


def _read(eng, name, args):
    owner = door.person(eng)
    out = door.act(eng, name, args, owner)
    assert out["kind"] == "read", out
    return out


@pytest.fixture
def warehouses(monkeypatch):
    from erpclaw_core import approval_scope
    from erpclaw_core.plugins import REGISTRY
    from erpclaw_stock import warehouses as wh

    for contract in wh.CONTRACTS:
        for callback in ("run", "preview", "commit", "read_set", "find_by_operation_key"):
            fn = getattr(contract, callback)
            if fn is not None:
                setattr(contract, callback,
                        approval_scope._wrap_contract(fn, "stock", contract.name, callback))
        monkeypatch.setitem(REGISTRY.contracts, contract.name, contract)
        monkeypatch.setitem(REGISTRY.contract_plugin, contract.name, "stock")
    return wh


def _own(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    eng = empty_books()
    setup.create_own_books(eng)
    db.mark_demo(eng, db.EVAL_MARK)
    owner = door.person(eng)
    card = door.act(eng, "set_up_company", {
        "name": "Leeds Test Co", "currency": "USD",
        "fiscal_year_start_month": 1, "date_order": "MDY",
        "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    return eng


def test_empty_books_list_none(monkeypatch, warehouses):
    eng = _own(monkeypatch)
    try:
        out = _read(eng, "list_warehouses", {})
        assert out["data"] == {"count": 0, "default": None, "accounts": {}}
        assert out["amounts"] == []
    finally:
        drop_everything(eng)
        eng.dispose()


def test_two_stores_with_values_and_accounts(monkeypatch, warehouses):
    eng = _own(monkeypatch)
    try:
        _approve(eng, _propose(eng, "add_warehouse", {"name": "Main Warehouse", "default": True}))
        owner = door.person(eng)
        card = door.act(eng, "add_account",
                        {"name": "Inventory - Leeds", "parent": "1000", "number": "1301"}, owner)
        assert card["kind"] == "card", card
        posted = door.approve(eng, card["card_id"], card["digest"], owner)
        assert posted["kind"] == "posted", posted
        assert posted["data"] == {"number": "1301", "name": "Inventory - Leeds"}
        with eng.begin() as conn:
            ctx = company_ctx(conn)
            conn.execute(m.account.update().where(
                m.account.c.company_id == ctx.company_id, m.account.c.number == "1301").values(
                account_type="stock"))
        card = _propose(eng, "add_warehouse", {"name": "Leeds", "account": "1301"})
        assert dict(card.card["lines"])["Inventory account"] == "1301 Inventory - Leeds"
        out = _approve(eng, card)
        assert out.data == {"name": "Leeds"}
        assert out.figures == [] and out.amounts == []
        _approve(eng, _propose(eng, "add_item", {"name": "Widget", "price": "20.00",
                                                                              "unit": "each", "kind": "stock",
                                                                              "valuation_method": "fifo",
                                                                              "warehouse": "Main Warehouse"}))
        _approve(eng, _propose(eng, "add_supplier", {"name": "Elm Bearing Foundry"}))
        _approve(eng, _propose(eng, "record_goods_received", {
            "supplier": "Elm Bearing Foundry", "settlement": "still_owed", "warehouse": "Main Warehouse",
            "lines": [{"item": "Widget", "quantity": "256", "rate": "12.00"}]}))
        seen = _read(eng, "list_warehouses", {})
        assert seen["data"] == {"count": 2, "default": "Main Warehouse",
                                "accounts": {"Main Warehouse": "1300", "Leeds": "1301"}}
        assert [(a["what"], a["of"], a["value"]) for a in seen["amounts"]] == [
            ("value", "Main Warehouse", "3072.00"), ("value", "Leeds", "0.00")]
        assert "Main Warehouse" in seen["text"] and "Leeds" in seen["text"]
        assert "3072.00" in seen["text"].replace("3,072.00", "3072.00")
    finally:
        drop_everything(eng)
        eng.dispose()


def test_receipt_into_each_store_lists_both_values(monkeypatch, warehouses):
    eng = _own(monkeypatch)
    try:
        _approve(eng, _propose(eng, "add_warehouse", {"name": "Main Warehouse", "default": True}))
        _approve(eng, _propose(eng, "add_warehouse", {"name": "Leeds"}))
        _approve(eng, _propose(eng, "add_item", {"name": "Widget", "price": "20.00",
                                                "unit": "each", "kind": "stock",
                                                "valuation_method": "fifo",
                                                "warehouse": "Main Warehouse"}))
        _approve(eng, _propose(eng, "add_supplier", {"name": "Elm Bearing Foundry"}))
        _approve(eng, _propose(eng, "record_goods_received", {
            "supplier": "Elm Bearing Foundry", "settlement": "still_owed", "warehouse": "Main Warehouse",
            "lines": [{"item": "Widget", "quantity": "10", "rate": "12.00"}]}))
        _approve(eng, _propose(eng, "record_goods_received", {
            "supplier": "Elm Bearing Foundry", "settlement": "still_owed", "warehouse": "Leeds",
            "lines": [{"item": "Widget", "quantity": "5", "rate": "12.00"}]}))
        seen = _read(eng, "list_warehouses", {})
        assert seen["data"]["count"] == 2
        assert seen["data"]["default"] == "Main Warehouse"
        assert [(a["of"], a["value"]) for a in seen["amounts"]] == [
            ("Main Warehouse", "120.00"), ("Leeds", "60.00")]
    finally:
        drop_everything(eng)
        eng.dispose()
