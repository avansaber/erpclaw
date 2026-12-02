"""Adding warehouses through the real card path."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import approvals, db, door, setup
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import REGISTRY
from erpclaw_stock import service as stock


def _propose(eng, name, args):
    card = approvals.propose(eng, REGISTRY.contracts[name], args)
    assert card.status == "card", (card.status, card.text)
    return card


def _approve(eng, card):
    out = approvals.approve(eng, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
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


def _own_engine(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    eng = empty_books()
    setup.create_own_books(eng)
    db.mark_demo(eng, db.EVAL_MARK)
    return eng


@pytest.fixture
def own(monkeypatch, warehouses):
    eng = _own_engine(monkeypatch)
    owner = door.person(eng)
    card = door.act(eng, "set_up_company", {
        "name": "Leeds Test Co", "currency": "USD",
        "fiscal_year_start_month": 1, "date_order": "MDY",
        "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    try:
        yield eng
    finally:
        drop_everything(eng)
        eng.dispose()


def _add(eng, args):
    card = _propose(eng, "add_warehouse", args)
    return card, _approve(eng, card)


def test_add_with_no_account_fills_the_one_inventory_account(own):
    card, out = _add(own, {"name": "Leeds"})
    assert card.card["title"] == "Add a warehouse"
    lines = dict(card.card["lines"])
    assert lines["Warehouse"] == "Leeds"
    assert lines["Inventory account"] == "1300 Inventory"
    assert lines["Default"] == "no"
    assert card.card["books"] == ["Nothing is posted."]
    assert card.card["amounts"] == []
    filled = {e["field"]: e["value"] for e in card.card.get("filled_in", [])}
    assert filled == {"account": "1300"}
    assert out.text == "Added the warehouse Leeds."
    assert out.data == {"name": "Leeds"}
    assert out.figures == [] and out.amounts == []
    with own.connect() as conn:
        ctx = company_ctx(conn)
        rows = stock.warehouses(ctx)
    assert [(w["name"], w["is_default"]) for w in rows] == [("Leeds", False)]


def test_add_names_an_inventory_account_by_number_and_name(own):
    with own.begin() as conn:
        ctx = company_ctx(conn)
        inv = ctx.conn.execute(select(m.account).where(
            m.account.c.company_id == ctx.company_id, m.account.c.number == "1300")).mappings().one()
        ctx.conn.execute(m.account.insert().values(
            id="acc-leeds-1", company_id=ctx.company_id, number="1301", name="Inventory - Leeds",
            root_type="asset", account_type="stock", is_group=False, parent_id=inv["parent_id"], frozen=False))
    card = _propose(own, "add_warehouse", {"name": "Leeds", "account": "1301"})
    lines = dict(card.card["lines"])
    assert lines["Inventory account"] == "1301 Inventory - Leeds"
    assert card.card.get("filled_in", []) == []
    out = _approve(own, card)
    assert out.data == {"name": "Leeds"}
    card2 = _propose(own, "add_warehouse", {"name": "York", "account": "Inventory - Leeds"})
    assert dict(card2.card["lines"])["Inventory account"] == "1301 Inventory - Leeds"
    _approve(own, card2)


def test_add_with_two_inventory_accounts_asks_which(own):
    with own.begin() as conn:
        ctx = company_ctx(conn)
        inv = ctx.conn.execute(select(m.account).where(
            m.account.c.company_id == ctx.company_id, m.account.c.number == "1300")).mappings().one()
        ctx.conn.execute(m.account.insert().values(
            id="acc-leeds-2", company_id=ctx.company_id, number="1301", name="Inventory - Leeds",
            root_type="asset", account_type="stock", is_group=False, parent_id=inv["parent_id"], frozen=False))
    with pytest.raises(Refusal) as caught:
        approvals.propose(own, REGISTRY.contracts["add_warehouse"], {"name": "Leeds"})
    assert caught.value.code == "account_ambiguous"
    assert caught.value.data["field"] == "account"
    assert "1300 Inventory" in caught.value.options and "1301 Inventory - Leeds" in caught.value.options


def test_add_with_a_non_inventory_account_is_refused(own):
    with pytest.raises(Refusal) as caught:
        approvals.propose(own, REGISTRY.contracts["add_warehouse"], {"name": "Leeds", "account": "1100"})
    assert caught.value.code == "not_inventory_account"
    with own.begin() as conn:
        ctx = company_ctx(conn)
        ctx.conn.execute(m.account.update().where(
            m.account.c.company_id == ctx.company_id, m.account.c.number == "1300").values(frozen=True))
    with pytest.raises(Refusal) as caught:
        approvals.propose(own, REGISTRY.contracts["add_warehouse"], {"name": "Leeds", "account": "1300"})
    assert caught.value.code == "frozen_account"


def test_add_with_a_name_that_exists_is_refused(own):
    _add(own, {"name": "Leeds"})
    with pytest.raises(Refusal) as caught:
        approvals.propose(own, REGISTRY.contracts["add_warehouse"], {"name": "leeds"})
    assert caught.value.code == "warehouse_exists"


def test_add_default_points_to_the_change_tool(own):
    _add(own, {"name": "Main Warehouse", "default": True})
    with pytest.raises(Refusal) as caught:
        approvals.propose(own, REGISTRY.contracts["add_warehouse"], {"name": "Leeds", "default": True})
    assert caught.value.code == "default_warehouse_exists"
    assert "change_warehouse" in caught.value.message


def test_add_first_default_and_card_through_the_door(own):
    owner = door.person(own)
    card = door.act(own, "add_warehouse", {"name": "Main Warehouse", "default": True}, owner)
    assert card["kind"] == "card", card
    assert card["action"] == "add_warehouse"
    posted = door.approve(own, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"name": "Main Warehouse"}
    assert posted["ledger"] == []
