"""Changing warehouses through the real card path."""
from __future__ import annotations

import pytest

from conftest import IS_SQLITE_RUN, drop_everything, empty_books
from erpclaw_core import approvals, db, door, setup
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


@pytest.fixture
def own(monkeypatch, warehouses):
    from sqlalchemy import text

    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    eng = empty_books()
    setup.create_own_books(eng)
    db.mark_demo(eng, db.EVAL_MARK)
    if not IS_SQLITE_RUN:  # the guard trigger exists only on PostgreSQL books
        with eng.begin() as conn:
            conn.execute(text("""
    CREATE OR REPLACE FUNCTION stock_warehouse_change_guard()
    RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'stock_warehouse: DELETE refused';
      END IF;
      IF OLD.id IS DISTINCT FROM NEW.id
         OR OLD.company_id IS DISTINCT FROM NEW.company_id
         OR OLD.account_id IS DISTINCT FROM NEW.account_id
         OR OLD.position IS DISTINCT FROM NEW.position
         OR OLD.created_at IS DISTINCT FROM NEW.created_at THEN
        RAISE EXCEPTION 'stock_warehouse: UPDATE refused';
      END IF;
      RETURN NEW;
    END $$;
    DROP TRIGGER IF EXISTS stock_warehouse_no_change ON stock_warehouse;
    CREATE TRIGGER stock_warehouse_no_change
      BEFORE UPDATE OR DELETE ON stock_warehouse
      FOR EACH ROW EXECUTE FUNCTION stock_warehouse_change_guard();
    """))
    owner = door.person(eng)
    card = door.act(eng, "set_up_company", {
        "name": "Leeds Test Co", "currency": "USD",
        "fiscal_year_start_month": 1, "date_order": "MDY",
        "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    for args in ({"name": "Main Warehouse", "default": True}, {"name": "Leeds"}):
        _approve(eng, _propose(eng, "add_warehouse", args))
    try:
        yield eng
    finally:
        drop_everything(eng)
        eng.dispose()


def _names(eng):
    with eng.connect() as conn:
        rows = stock.warehouses(company_ctx(conn))
    return {w["name"]: w["is_default"] for w in rows}


def test_rename_through_the_card(own):
    card = _propose(own, "change_warehouse", {"warehouse": "Leeds", "name": "Leeds Store"})
    assert card.card["title"] == "Change a warehouse"
    lines = dict(card.card["lines"])
    assert lines["Warehouse"] == "Leeds"
    assert lines["Name"] == "Leeds → Leeds Store"
    assert "Default" not in lines
    assert card.card["books"] == ["Nothing is posted."]
    out = _approve(own, card)
    assert out.data == {"name": "Leeds Store"}
    assert _names(own) == {"Main Warehouse": True, "Leeds Store": False}


def test_default_moves_old_first_in_one_commit(own):
    card = _propose(own, "change_warehouse", {"warehouse": "Leeds", "default": True})
    lines = dict(card.card["lines"])
    assert lines["Default"] == "no → yes (Main Warehouse stops being the default)"
    out = _approve(own, card)
    assert out.data == {"name": "Leeds"}
    assert _names(own) == {"Main Warehouse": False, "Leeds": True}


def test_rename_and_default_move_together(own):
    card = _propose(own, "change_warehouse",
                    {"warehouse": "Leeds", "name": "Leeds Store", "default": True})
    lines = dict(card.card["lines"])
    assert lines["Name"] == "Leeds → Leeds Store"
    assert "Main Warehouse stops being the default" in lines["Default"]
    _approve(own, card)
    assert _names(own) == {"Main Warehouse": False, "Leeds Store": True}


def test_clearing_the_default_is_refused(own):
    with pytest.raises(Refusal) as caught:
        _propose(own, "change_warehouse", {"warehouse": "Main Warehouse", "default": False})
    assert caught.value.code == "warehouse_default_required"
    assert caught.value.message == ("Main Warehouse is the default warehouse; "
                                    "make another warehouse the default instead.")


def test_nothing_to_change_is_refused(own):
    with pytest.raises(Refusal) as caught:
        _propose(own, "change_warehouse", {"warehouse": "Leeds"})
    assert caught.value.code == "change_missing"
    with pytest.raises(Refusal) as caught:
        _propose(own, "change_warehouse", {"warehouse": "Leeds", "name": "Leeds"})
    assert caught.value.code == "change_missing"


def test_rename_to_an_existing_name_is_refused(own):
    with pytest.raises(Refusal) as caught:
        _propose(own, "change_warehouse", {"warehouse": "Leeds", "name": "main warehouse"})
    assert caught.value.code == "warehouse_exists"


def test_unknown_warehouse_lists_choices(own):
    with pytest.raises(Refusal) as caught:
        _propose(own, "change_warehouse", {"warehouse": "York", "default": True})
    assert caught.value.code == "warehouse_unknown"
    labels = {c["label"] for c in caught.value.data["choices"]}
    assert labels == {"Main Warehouse", "Leeds"}


def test_change_through_the_door(own):
    owner = door.person(own)
    card = door.act(own, "change_warehouse", {"warehouse": "Leeds", "default": True}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(own, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"name": "Leeds"}
    assert posted["ledger"] == []
    assert _names(own) == {"Main Warehouse": False, "Leeds": True}
