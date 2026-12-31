"""A taxed bill takes over its goods receipt's payable.

A goods receipt has no tax, so the takeover compares the untaxed amounts,
never the totals. The bill takes over the receipt's open item as the receipt takeover does
(the item keeps its amount, only its number moves), posts only its tax
(Dr input tax / Cr Accounts Payable) with a second open item for the tax,
keeps its tax lines, and one pay_supplier settles both items. A receipt
entered at the gross price refuses ``bill_differs_from_receipt``; a partly
paid receipt says what is left; a currency mismatch refuses the new code
``bill_currency_differs`` naming both currencies.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id
from erpclaw_core.payable_tables import supplier_payable
from erpclaw_purchases import tables as bill_tables
from erpclaw_stock import service as stock

SUPPLIER = "Copperline Metals"
ITEM = "Copper Rod"
GR_DATE = "2026-10-20"
BILL_DATE = "2026-10-21"


def _company(engine) -> str:
    with engine.connect() as conn:
        return conn.execute(select(m.company.c.id)).scalar_one()


def _setup(engine, cid) -> None:
    with engine.begin() as conn:
        stock.create_warehouse(company_ctx(conn, company_id=cid), "Main Warehouse", None, default=True)
        iid = new_id()
        conn.execute(m.item.insert().values(id=iid, company_id=cid, name=ITEM,
                                            unit="unit", standard_rate="10.00"))
        stock.make_stock_item(company_ctx(conn, company_id=cid), iid, "moving_average", None)
        conn.execute(m.party.insert().values(id=new_id(), company_id=cid, kind="supplier",
                                             name=SUPPLIER))


def _add_tax(engine, owner, name="INPUT10", rate="10"):
    card = door.act(engine, "add_tax_rate", {"name": name, "kind": "purchase", "rate": rate}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _receive(engine, owner, quantity="92", rate="10.00", day=GR_DATE) -> str:
    card = door.act(engine, "record_goods_received", {
        "supplier": SUPPLIER,
        "lines": [{"item": ITEM, "quantity": quantity, "rate": rate}],
        "date": day, "settlement": "still_owed"}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted["data"]["number"]


def _open_payables(engine, cid):
    with engine.connect() as conn:
        supplier_id = conn.execute(select(m.party.c.id).where(
            m.party.c.company_id == cid, m.party.c.name == SUPPLIER)).scalar_one()
        return [dict(r) for r in conn.execute(select(supplier_payable).where(
            supplier_payable.c.company_id == cid,
            supplier_payable.c.supplier_id == supplier_id,
            supplier_payable.c.status == "open")).mappings()]


def _bill_id(engine, cid, number) -> str:
    with engine.connect() as conn:
        return conn.execute(select(bill_tables.purchase_bill.c.id).where(
            bill_tables.purchase_bill.c.company_id == cid,
            bill_tables.purchase_bill.c.number == number)).scalar_one()


def _stored_tax(engine, voucher_id):
    from erpclaw_core.db import metadata

    line = metadata.tables["tax_line"]
    link = metadata.tables["tax_line_tax"]
    with engine.connect() as conn:
        rows = [dict(r) for r in conn.execute(select(line).where(
            line.c.voucher_type == "supplier_bill",
            line.c.voucher_id == voucher_id).order_by(line.c.kind)).mappings()]
        links = [dict(r) for r in conn.execute(select(link)).mappings()]
    return rows, links


def _rows(card):
    return {row["label"]: row for row in card["rows"]}


def test_taxed_takeover_posts_only_its_tax_and_opens_two_items(engine):
    owner = door.person(engine)
    cid = _company(engine)
    _setup(engine, cid)
    _add_tax(engine, owner)
    gr_number = _receive(engine, owner)
    assert gr_number == "GR-2026-00001"
    card = door.act(engine, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "920.00", "taxes": ["INPUT10"]}],
        "date": BILL_DATE, "goods_received": gr_number}, owner)
    assert card["kind"] == "card", card
    assert card["warnings"] == ["This bill cannot be cancelled later. Compare it with the supplier's paper first."]
    rows = _rows(card)
    assert rows["Total"]["value"] == "1,012.00 USD"
    assert rows["Untaxed"]["value"] == "920.00 USD"
    assert rows[f"Owed to {SUPPLIER} after this bill"]["value"] == "1,012.00 USD"
    goods_row = rows["Goods received"]
    assert gr_number in goods_row["value"] and "920.00" in goods_row["value"]
    assert [(b["text"], b["amount"]) for b in card["books"]] == [
        (f"{gr_number} already opened the payable, and this bill takes it over; "
         "only its tax is posted.", None),
        ("INPUT10 +92.00", "92.00"),
        (f"Accounts Payable ({SUPPLIER}) +92.00", "92.00")]
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    bill_number = posted["data"]["number"]
    assert posted["data"]["total"] == "1012.00"
    assert posted["ledger"][0]["lines"] == [
        {"account": "2210", "name": "Tax payable \u2014 INPUT10", "side": "debit",
         "amount": "92.00", "party": None},
        {"account": "2100", "name": "Accounts Payable", "side": "credit",
         "amount": "92.00", "party": SUPPLIER}]
    rows = _open_payables(engine, cid)
    assert len(rows) == 2
    taken = next(r for r in rows if r["source_type"] == "stock_goods_received")
    tax = next(r for r in rows if r["source_type"] == "supplier_bill")
    assert taken["source_number"] == bill_number
    assert taken["amount"] == taken["outstanding"] == Decimal("920.00")
    assert tax["source_number"] == bill_number
    assert tax["source_id"] == _bill_id(engine, cid, bill_number)
    assert tax["amount"] == tax["outstanding"] == Decimal("92.00")
    stored, links = _stored_tax(engine, tax["source_id"])
    assert [(r["kind"], r["base"], r["amount"], r["direction"]) for r in stored] == [
        ("base", Decimal("920.00"), Decimal("920.00"), "in"),
        ("tax", Decimal("920.00"), Decimal("92.00"), "in")]
    assert len(links) == 1 and links[0]["owner_type"] == "bill_line"
    read = door.act(engine, "get_metric", {"metric": "payables"}, owner)
    assert read["kind"] == "read", read
    assert read["data"]["value"] == "1012.00"


def test_one_payment_clears_both_takeover_items(engine):
    owner = door.person(engine)
    cid = _company(engine)
    _setup(engine, cid)
    _add_tax(engine, owner)
    gr_number = _receive(engine, owner)
    card = door.act(engine, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "920.00", "taxes": ["INPUT10"]}],
        "date": BILL_DATE, "goods_received": gr_number}, owner)
    assert card["kind"] == "card", card
    bill_number = door.approve(engine, card["card_id"], card["digest"], owner)["data"]["number"]
    card = door.act(engine, "pay_supplier", {"supplier": SUPPLIER, "amount": "1012.00"}, owner)
    assert card["kind"] == "card", card
    applied = [row for row in card["rows"] if row["label"] == f"Applied to {bill_number}"]
    assert len(applied) == 2
    paid = door.approve(engine, card["card_id"], card["digest"], owner)
    assert paid["kind"] == "posted", paid
    assert _open_payables(engine, cid) == []
    read = door.act(engine, "get_metric", {"metric": "payables"}, owner)
    assert read["data"]["value"] == "0.00"


def test_gross_receipt_refuses_on_the_untaxed_amount(engine):
    owner = door.person(engine)
    cid = _company(engine)
    _setup(engine, cid)
    _add_tax(engine, owner)
    gr_number = _receive(engine, owner, quantity="1012", rate="1.00")
    res = door.act(engine, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "920.00", "taxes": ["INPUT10"]}],
        "date": BILL_DATE, "goods_received": gr_number}, owner)
    assert res["kind"] == "refusal", res
    assert res["code"] == "bill_differs_from_receipt"
    assert res["text"] == f"{gr_number} is owed at 1012.00; this bill is 920.00 untaxed."
    assert len(_open_payables(engine, cid)) == 1


def test_partly_paid_receipt_says_what_is_left(engine):
    owner = door.person(engine)
    cid = _company(engine)
    _setup(engine, cid)
    gr_number = _receive(engine, owner, quantity="30", rate="10.00")
    card = door.act(engine, "pay_supplier", {"supplier": SUPPLIER, "amount": "100.00"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    res = door.act(engine, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "300.00"}],
        "date": BILL_DATE, "goods_received": gr_number}, owner)
    assert res["kind"] == "refusal", res
    assert res["code"] == "bill_differs_from_receipt"
    assert res["text"] == (f"{gr_number} still owes 200.00 of 300.00; 100.00 is paid; "
                            "this bill is 300.00.")
    card = door.act(engine, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "200.00"}],
        "date": BILL_DATE, "goods_received": gr_number}, owner)
    assert card["kind"] == "card", card
    bill_number = door.approve(engine, card["card_id"], card["digest"], owner)["data"]["number"]
    rows = _open_payables(engine, cid)
    assert len(rows) == 1
    assert rows[0]["source_number"] == bill_number
    assert rows[0]["amount"] == Decimal("300.00")
    assert rows[0]["outstanding"] == Decimal("200.00")


def test_currency_mismatch_refuses_naming_both_currencies(engine):
    owner = door.person(engine)
    cid = _company(engine)
    _setup(engine, cid)
    gr_number = _receive(engine, owner)
    res = door.act(engine, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "920.00"}],
        "date": BILL_DATE, "currency": "EUR", "rate": "1.1",
        "goods_received": gr_number}, owner)
    assert res["kind"] == "refusal", res
    assert res["code"] == "bill_currency_differs"
    assert "EUR" in res["text"] and "USD" in res["text"]
    assert res["text"] == f"{gr_number} is owed in USD, but this bill is in EUR."
    assert len(_open_payables(engine, cid)) == 1


def test_unpaid_bill_count_counts_the_takeover_as_one_bill(engine):
    owner = door.person(engine)
    cid = _company(engine)
    _setup(engine, cid)
    _add_tax(engine, owner)
    gr_number = _receive(engine, owner)
    card = door.act(engine, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "920.00", "taxes": ["INPUT10"]}],
        "date": BILL_DATE, "goods_received": gr_number}, owner)
    assert card["kind"] == "card", card
    assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    read = door.act(engine, "get_metric", {"metric": "unpaid_bill_count"}, owner)
    assert read["kind"] == "read", read
    assert read["data"]["value"] == "1"


def test_taxed_bill_without_receipt_warns_and_opens_a_second_payable(engine):
    owner = door.person(engine)
    cid = _company(engine)
    _setup(engine, cid)
    _add_tax(engine, owner)
    gr_number = _receive(engine, owner)
    card = door.act(engine, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "920.00", "taxes": ["INPUT10"]}],
        "date": BILL_DATE}, owner)
    assert card["kind"] == "card", card
    supplier_line, owed_line, advice = card["warnings"]
    assert SUPPLIER in supplier_line and "still owed" in supplier_line
    assert owed_line.startswith("Still owed on")
    assert gr_number in owed_line and "920.00" in owed_line
    assert "goods_received" in advice and "instead of opening a second one" in advice
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    rows = _open_payables(engine, cid)
    assert sorted(r["source_type"] for r in rows) == ["stock_goods_received", "supplier_bill"]
    assert sum((r["outstanding"] for r in rows), Decimal("0")) == Decimal("1932.00")
    read = door.act(engine, "get_metric", {"metric": "payables"}, owner)
    assert read["data"]["value"] == "1932.00"
