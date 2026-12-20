"""The warehouse tools as the model and the books server see them."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest
from conftest import IS_SQLITE_RUN, drop_everything, empty_books
from erpclaw_core import approvals, db, door, setup
from erpclaw_core.contracts import WriteContract, moves_money, no_date_reason_problem
from erpclaw_core.declarations import AreaDecl, ToolPlace
from erpclaw_core.plugins import REGISTRY

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "books_server"))
from test_books_server_helpers import build_open, meta, tool_payload  # noqa: E402

from mcp import Client  # noqa: E402


@pytest.fixture
def warehouses(monkeypatch):
    from erpclaw_core import approval_scope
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
def warehouse_change(engine):
    from sqlalchemy import text

    if not IS_SQLITE_RUN:  # the guard trigger exists only on PostgreSQL books
        with engine.begin() as conn:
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
    return engine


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


def test_contract_shapes(monkeypatch, warehouses):
    assert moves_money(REGISTRY.contracts["add_warehouse"]) is False
    assert moves_money(REGISTRY.contracts["change_warehouse"]) is False
    assert no_date_reason_problem(REGISTRY.contracts["add_warehouse"]) is None
    assert no_date_reason_problem(REGISTRY.contracts["change_warehouse"]) is None
    assert isinstance(REGISTRY.contracts["list_warehouses"], WriteContract) is False
    assert REGISTRY.contracts["list_warehouses"].amounts == ("value",)
    schemas = {c.name: c.tool_schema() for c in warehouses.CONTRACTS}
    assert set(schemas) == {"add_warehouse", "change_warehouse", "list_warehouses"}
    add_props = schemas["add_warehouse"]["function"]["parameters"]["properties"]
    assert set(add_props) == {"name", "account", "default"}
    assert schemas["add_warehouse"]["function"]["parameters"]["required"] == ["name"]
    change_props = schemas["change_warehouse"]["function"]["parameters"]["properties"]
    assert set(change_props) == {"warehouse", "name", "default"}
    assert schemas["change_warehouse"]["function"]["parameters"]["required"] == ["warehouse"]
    assert "account" not in change_props
    assert warehouses.DECLARES["tool_areas"] == {
        "add_warehouse": ToolPlace(area="stock_setup", place=10),
        "change_warehouse": ToolPlace(area="stock_setup", place=20),
        "list_warehouses": ToolPlace(area="stock_setup", place=30)}
    assert warehouses.DECLARES["areas"] == [
        AreaDecl(key="stock_setup", words="warehouses, barcodes, item categories and the catalog; "
                                          "stock by item, warehouse, lot and serial", place=74)]


def test_each_write_posts_nothing_and_leaves_money(engine, warehouses, warehouse_change):
    from test_moves_money import no_money_snapshot

    before = no_money_snapshot(engine)
    assert before["posting"] and before["ledger_entry"]
    for name, args in (("add_warehouse", {"name": "North Store"}),
                       ("change_warehouse", {"warehouse": "North Store",
                                             "name": "North Storefront"})):
        card = approvals.propose(engine, REGISTRY.contracts[name], args)
        assert card.status == "card", (name, card.status, card.text)
        assert [a for a in card.card["amounts"] if a["where"] == "books"] == []
        out = approvals.approve(engine, card.approval_id, card.digest)
        assert out.status == "committed", (name, out.status, out.text)
    after = no_money_snapshot(engine)
    assert before == after


def test_read_through_the_books_server_tool_call(monkeypatch, warehouses):
    async def scenario():
        eng = _own(monkeypatch)
        try:
            owner = door.person(eng)
            card = approvals.propose(eng, REGISTRY.contracts["add_warehouse"],
                                     {"name": "Main Warehouse", "default": True})
            approvals.approve(eng, card.approval_id, card.digest)
            built = build_open(eng, owner)
            async with Client(built.mcp_server, mode="legacy") as client:
                result = await client.call_tool("list_warehouses", {}, meta=meta("s-wh-list"))
                payload = tool_payload(result)
                assert payload["kind"] == "read", payload
                assert payload["data"]["count"] == 1
                assert payload["amounts"][0]["what"] == "value"
                card_call = await client.call_tool("add_warehouse", {"name": "Leeds"},
                                                   meta=meta("s-wh-add"))
                card_payload = tool_payload(card_call)
                assert card_payload["kind"] in ("card", "card_waits"), card_payload
                assert card_payload["action"] == "add_warehouse"
        finally:
            drop_everything(eng)
            eng.dispose()

    asyncio.run(scenario())
