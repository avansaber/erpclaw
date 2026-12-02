"""A second account may hold the stock role: with one, every resolution path answers as before."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import door, ledger
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx, new_id
from erpclaw_stock import service as stock
from erpclaw_stock.service import Trusted

DAY = date(2026, 10, 1)
STOCK_TEXT = ("1300 Inventory can only be changed by stock actions: "
              "goods received, opening stock, a stock count.")


def _ids(engine) -> dict:
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        rows = conn.execute(select(m.account.c.number, m.account.c.id).where(
            m.account.c.company_id == ctx.company_id)).all()
        item = conn.execute(select(m.item.c.id).where(
            m.item.c.company_id == ctx.company_id, m.item.c.name == "Copper Wire")).scalar_one()
    return {**dict(rows), "item": item, "company": ctx.company_name}


def _approve(engine, owner, action, fields):
    card = door.act(engine, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _receive(engine, item, warehouse, qty="10", rate="5.00"):
    trusted = Trusted("the test's stock receipt")
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        out = stock.receive(ctx, f"gr-{new_id()[:8]}", item, warehouse, qty, rate, DAY, trusted=trusted)
        trusted.verify(ctx)
    return out


def _stocked(engine):
    ids = _ids(engine)
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        stock.make_stock_item(ctx, ids["item"], "moving_average")
        main = stock.create_warehouse(ctx, "Main Store", default=True)
    return ids, main


def test_with_one_stock_account_every_path_answers_as_before(engine):
    owner = door.person(engine)
    ids, main = _stocked(engine)
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        assert ledger.account_by_type(ctx, "stock")["number"] == "1300"
        assert stock.role_account(ctx, "stock") == ids["1300"]
        wh = stock.warehouse(ctx, main)
        assert wh["account_id"] == ids["1300"]
        assert stock.inventory_account(ctx, wh) == ids["1300"]
        assert ids["1300"] in stock.stock_role_accounts(ctx)
    out = _receive(engine, ids["item"], main)
    assert out["value"] == "50.00"
    by_account = {ln["account"]: (ln["debit"], ln["credit"]) for ln in out["ledger_lines"]}
    assert by_account[ids["1300"]] == ("50.00", "0.00")
    with engine.connect() as conn:
        assert stock.verify_stock(company_ctx(conn)) == []
    report = door.act(engine, "get_report", {"report": "cash_flow"}, owner)
    assert report["kind"] == "read", report
    out = door.act(engine, "record_journal", {"date": "2026-01-31", "lines": [
        {"account": "1300", "debit": "500.00", "credit": None},
        {"account": "1100", "debit": None, "credit": "500.00"}]}, owner)
    assert (out["kind"], out["code"], out["text"]) == ("refusal", "stock_account", STOCK_TEXT)


def test_change_account_sets_stock_on_a_second_account(engine):
    owner = door.person(engine)
    _approve(engine, owner, "add_account",
             {"name": "Warehouse Stock", "parent": "1000", "number": "1301"})
    posted = _approve(engine, owner, "change_account", {"account": "1301", "role": "stock"})
    assert posted["text"] == "1301 Warehouse Stock now holds the inventory role."
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        assert ledger.account_by_number(ctx, "1301")["account_type"] == "stock"


def test_with_two_stock_accounts_a_lookup_asks_and_each_warehouse_keeps_its_own(engine):
    owner = door.person(engine)
    ids, main = _stocked(engine)
    _approve(engine, owner, "add_account",
             {"name": "Warehouse Stock", "parent": "1000", "number": "1301"})
    _approve(engine, owner, "change_account", {"account": "1301", "role": "stock"})
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        with pytest.raises(Refusal) as caught:
            ledger.account_by_type(ctx, "stock")
        assert caught.value.code == "several_stock_accounts"
        assert caught.value.message == (f"{ids['company']} has more than one inventory account; "
                                        "say which one.")
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        with pytest.raises(Refusal) as caught:
            stock.create_warehouse(ctx, "Second Store")
        assert caught.value.code == "account_ambiguous"
        assert caught.value.message == ("Which inventory account should Second Store use: "
                                        "1300 Inventory; 1301 Warehouse Stock?")
        second = stock.create_warehouse(ctx, "Second Store",
                                            ledger.account_by_number(ctx, "1301")["id"])
        assert stock.warehouse(ctx, second)["account_id"] == ledger.account_by_number(ctx, "1301")["id"]
    first = _receive(engine, ids["item"], main)
    assert ids["1300"] in {ln["account"] for ln in first["ledger_lines"]}
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        second_id = ledger.account_by_number(ctx, "1301")["id"]
    second_out = _receive(engine, ids["item"], second)
    by_account = {ln["account"]: (ln["debit"], ln["credit"]) for ln in second_out["ledger_lines"]}
    assert by_account[second_id] == ("50.00", "0.00")
    with engine.connect() as conn:
        assert stock.verify_stock(company_ctx(conn)) == []
    out = door.act(engine, "record_journal", {"date": "2026-01-31", "lines": [
        {"account": "1301", "debit": "500.00", "credit": None},
        {"account": "1100", "debit": None, "credit": "500.00"}]}, owner)
    assert (out["kind"], out["code"]) == ("refusal", "stock_account")
    assert out["text"] == ("1301 Warehouse Stock can only be changed by stock actions: "
                           "goods received, opening stock, a stock count.")


def test_recategorize_onto_the_second_stock_account_refuses(engine):
    owner = door.person(engine)
    _approve(engine, owner, "add_account",
             {"name": "Warehouse Stock", "parent": "1000", "number": "1301"})
    _approve(engine, owner, "change_account", {"account": "1301", "role": "stock"})
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        bank = ledger.account_by_number(ctx, "1100")["id"]
        rent = ledger.account_by_number(ctx, "6100")["id"]
        ledger.post(ctx, date(2026, 1, 9), "journal", "JE-2026-00004",
                    [ledger.Line(rent, debit=Decimal("45.00")), ledger.Line(bank, credit=Decimal("45.00"))])
    out = door.act(engine, "recategorize_transaction",
                   {"voucher": "JE-2026-00004", "line": 1, "account": "1301"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "stock_account", out
    assert out["text"] == ("1301 Warehouse Stock can only be changed by stock actions: "
                           "goods received, opening stock, a stock count.")


def test_cash_flow_is_unchanged_by_an_empty_second_stock_account(engine):
    owner = door.person(engine)
    before = door.act(engine, "get_report", {"report": "cash_flow"}, owner)
    assert before["kind"] == "read", before
    _approve(engine, owner, "add_account",
             {"name": "Warehouse Stock", "parent": "1000", "number": "1301"})
    _approve(engine, owner, "change_account", {"account": "1301", "role": "stock"})
    after = door.act(engine, "get_report", {"report": "cash_flow"}, owner)
    assert after["kind"] == "read", after
    assert after["data"] == before["data"]
    assert after["text"] == before["text"]
