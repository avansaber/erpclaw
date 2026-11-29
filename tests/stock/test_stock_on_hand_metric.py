"""The stock plugin registers the figure stock_on_hand. get_metric
passes the item (and the warehouse) to the figure.

After a goods receipt and a sale, get_metric stock_on_hand gives the quantity
on hand and a value equal to the stock account's balance; filtered by
warehouse and as of a past date. An unknown item refuses as other item fields
do; a missing item asks with the stock items as choices, and an unknown
warehouse refuses with the warehouses as choices.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import approvals, door, ledger
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id
from erpclaw_core.plugins import REGISTRY
from erpclaw_stock import service as stock


def _company(engine) -> str:
    with engine.connect() as conn:
        return conn.execute(select(m.company.c.id)).scalar_one()


def _warehouse(engine, cid, name, default=False) -> str:
    with engine.begin() as conn:
        ctx = company_ctx(conn, company_id=cid)
        return stock.create_warehouse(ctx, name, None, default=default)


def _item(engine, cid, name, rate="15.00", method="moving_average") -> str:
    with engine.begin() as conn:
        ctx = company_ctx(conn, company_id=cid)
        iid = new_id()
        conn.execute(m.item.insert().values(id=iid, company_id=cid, name=name,
                                            unit="unit", standard_rate=rate))
        stock.make_stock_item(ctx, iid, method, None)
    return iid


def _supplier(engine, cid, name) -> str:
    with engine.begin() as conn:
        pid = new_id()
        conn.execute(m.party.insert().values(id=pid, company_id=cid, kind="supplier",
                                             name=name))
    return pid


def _run(engine, cid, contract, **args):
    card = approvals.propose(engine, REGISTRY.contracts[contract], args, company_id=cid)
    assert card.status == "card", card.text
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out.text
    return out


def _receive(engine, cid, supplier, item, qty, rate, day, warehouse=None):
    args = {"supplier": supplier, "lines": [{"item": item, "quantity": qty, "rate": rate}],
            "date": day, "settlement": "still_owed"}
    if warehouse is not None:
        args["warehouse"] = warehouse
    return _run(engine, cid, "record_goods_received", **args)


def _sell(engine, cid, customer, item, qty, rate="15.00", warehouse=None):
    line = {"item": item, "quantity": qty, "rate": rate}
    if warehouse is not None:
        line["warehouse"] = warehouse
    return _run(engine, cid, "create_invoice", customer=customer, items=[line])


def _metric(engine, owner, **fields):
    return door.act(engine, "get_metric", {"metric": "stock_on_hand", **fields}, owner)


def _balance(engine, cid, account, as_of) -> Decimal:
    with engine.connect() as conn:
        return ledger.balance(company_ctx(conn, company_id=cid), account, as_of)


def _account_of(engine, cid, warehouse_name) -> str:
    with engine.connect() as conn:
        ctx = company_ctx(conn, company_id=cid)
        for wh in stock.warehouses(ctx):
            if wh["name"] == warehouse_name:
                return wh["account_id"]
    raise AssertionError(f"no warehouse {warehouse_name}")


def test_receipt_and_sale_give_qty_and_value_matching_the_stock_account(engine):
    cid, owner = _company(engine), door.person(engine)
    _warehouse(engine, cid, "Main Warehouse", default=True)
    _item(engine, cid, "Widget")
    _supplier(engine, cid, "Acme Supplies")
    _receive(engine, cid, "Acme Supplies", "Widget", "100", "10.00", "2026-09-01",
             warehouse="Main Warehouse")
    _sell(engine, cid, "Acme Corporation", "Widget", "30")
    read = _metric(engine, owner, item="Widget")
    assert read["kind"] == "read", read
    assert read["data"]["value"] == "700.00"
    assert read["data"]["rows"] == [{"name": "Main Warehouse", "value": "700.00"}]
    assert "70" in read["text"] and "moving_average" in read["text"]
    assert "26 Oct 2026" in read["text"]
    account = _account_of(engine, cid, "Main Warehouse")
    assert _balance(engine, cid, account, date(2026, 10, 26)) == Decimal("700.00")


def test_warehouse_filter_limits_to_that_warehouse(engine):
    cid, owner = _company(engine), door.person(engine)
    _warehouse(engine, cid, "Main Warehouse", default=True)
    _warehouse(engine, cid, "Secondary")
    _item(engine, cid, "Widget")
    _supplier(engine, cid, "Acme Supplies")
    _receive(engine, cid, "Acme Supplies", "Widget", "100", "10.00", "2026-09-01",
             warehouse="Main Warehouse")
    _receive(engine, cid, "Acme Supplies", "Widget", "50", "10.00", "2026-09-02",
             warehouse="Secondary")
    _sell(engine, cid, "Acme Corporation", "Widget", "20", warehouse="Main Warehouse")
    whole = _metric(engine, owner, item="Widget")
    assert whole["data"]["value"] == "1300.00"
    assert {r["name"]: r["value"] for r in whole["data"]["rows"]} == {
        "Main Warehouse": "800.00", "Secondary": "500.00"}
    main = _metric(engine, owner, item="Widget", warehouse="Main Warehouse")
    assert main["data"]["value"] == "800.00"
    assert main["data"]["rows"] == [{"name": "Main Warehouse", "value": "800.00"}]
    assert "80" in main["text"]
    second = _metric(engine, owner, item="Widget", warehouse="Secondary")
    assert second["data"]["value"] == "500.00"
    assert "50" in second["text"]


def test_past_date_gives_the_stock_as_of_that_date(engine):
    cid, owner = _company(engine), door.person(engine)
    _warehouse(engine, cid, "Main Warehouse", default=True)
    _item(engine, cid, "Widget")
    _supplier(engine, cid, "Acme Supplies")
    _receive(engine, cid, "Acme Supplies", "Widget", "100", "10.00", "2026-09-01",
             warehouse="Main Warehouse")
    _sell(engine, cid, "Acme Corporation", "Widget", "30")
    before = _metric(engine, owner, item="Widget",
                     period={"kind": "from_to", "start": "2026-09-01", "end": "2026-09-05"})
    assert before["kind"] == "read", before
    assert before["data"]["value"] == "1000.00"
    assert "100" in before["text"] and "05 Sep 2026" in before["text"]
    account = _account_of(engine, cid, "Main Warehouse")
    assert _balance(engine, cid, account, date(2026, 9, 5)) == Decimal("1000.00")
    now = _metric(engine, owner, item="Widget")
    assert now["data"]["value"] == "700.00"


def test_unknown_item_refuses_as_other_item_fields_do(engine):
    cid, owner = _company(engine), door.person(engine)
    _warehouse(engine, cid, "Main Warehouse", default=True)
    _item(engine, cid, "Red Widget")
    _item(engine, cid, "Blue Widget")
    refused = _metric(engine, owner, item="Green Gizmo")
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "item_unknown"
    assert refused["next_action"] == "add_item"
    ambiguous = _metric(engine, owner, item="Widget")
    assert ambiguous["kind"] == "refusal", ambiguous
    assert ambiguous["code"] == "item_ambiguous"
    assert {c["label"] for c in ambiguous["choices"]} == {"Red Widget", "Blue Widget"}


def test_missing_item_asks_with_the_stock_items_as_choices(engine):
    cid, owner = _company(engine), door.person(engine)
    _warehouse(engine, cid, "Main Warehouse", default=True)
    _item(engine, cid, "Red Widget")
    _item(engine, cid, "Blue Widget")
    refused = _metric(engine, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "item_missing"
    assert refused["field"] == "item"
    assert {c["label"] for c in refused["choices"]} == {"Red Widget", "Blue Widget"}


def test_unknown_warehouse_refuses_with_the_warehouses_as_choices(engine):
    cid, owner = _company(engine), door.person(engine)
    _warehouse(engine, cid, "Main Warehouse", default=True)
    _warehouse(engine, cid, "Secondary")
    _item(engine, cid, "Widget")
    refused = _metric(engine, owner, item="Widget", warehouse="Nowhere")
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "warehouse_unknown"
    assert refused["field"] == "warehouse"
    assert {c["label"] for c in refused["choices"]} == {"Main Warehouse", "Secondary"}
