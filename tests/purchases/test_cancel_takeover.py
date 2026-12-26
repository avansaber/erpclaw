"""A bill that took over a goods receipt is never half cancelled, and its list figure is its whole open amount.

1. A taxed takeover bill refuses cancel_bill with took_over_receipt, and the books do not change.
2. An untaxed takeover bill still refuses cancel_bill with took_over_receipt.
   A taxed takeover bill takes no supplier credit: its lines are account lines.
3. A bill without a takeover cancels as before.
4. list_bills shows a taxed takeover bill's whole open amount (1,012.00 unpaid; the rest and partly paid
   after a part payment); untaxed takeover and plain bills list as before.
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from bookdiff import changes, snapshot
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


def _record_taxed_takeover(engine, owner, gr_number) -> str:
    card = door.act(engine, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "920.00", "taxes": ["INPUT10"]}],
        "date": BILL_DATE, "goods_received": gr_number}, owner)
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


def _bill_row(engine, cid, number):
    with engine.connect() as conn:
        return dict(conn.execute(select(bill_tables.purchase_bill).where(
            bill_tables.purchase_bill.c.company_id == cid,
            bill_tables.purchase_bill.c.number == number)).mappings().one())


def _reversal_posting(engine, cid, bill_id):
    with engine.connect() as conn:
        return conn.execute(select(m.posting).where(
            m.posting.c.company_id == cid,
            m.posting.c.voucher_type == "supplier_bill:reversal",
            m.posting.c.voucher_id == bill_id)).mappings().first()


def _bill_line_text(out, bill_number):
    return next(line for line in out["text"].splitlines() if bill_number in line)


def test_taxed_takeover_cancel_refuses_and_changes_nothing(engine):
    owner = door.person(engine)
    cid = _company(engine)
    _setup(engine, cid)
    _add_tax(engine, owner)
    gr_number = _receive(engine, owner)
    bill_number = _record_taxed_takeover(engine, owner, gr_number)
    bill = _bill_row(engine, cid, bill_number)
    assert bill["status"] == "submitted"
    before_items = sorted(
        (r["source_type"], r["source_number"], str(r["amount"]), str(r["outstanding"]), r["status"])
        for r in _open_payables(engine, cid))
    assert before_items == [
        ("stock_goods_received", bill_number, "920.00", "920.00", "open"),
        ("supplier_bill", bill_number, "92.00", "92.00", "open"),
    ]
    before = snapshot(engine)
    out = door.act(engine, "cancel_bill", {"bill": bill_number}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "took_over_receipt", out
    assert bill_number in out["text"] and gr_number in out["text"], out
    assert "no posting of its own" in out["text"], out
    assert changes(before, snapshot(engine)) == {}
    assert _bill_row(engine, cid, bill_number)["status"] == "submitted"
    assert _reversal_posting(engine, cid, bill["id"]) is None
    after_items = sorted(
        (r["source_type"], r["source_number"], str(r["amount"]), str(r["outstanding"]), r["status"])
        for r in _open_payables(engine, cid))
    assert after_items == before_items


def test_untaxed_takeover_cancel_still_refuses(engine):
    owner = door.person(engine)
    cid = _company(engine)
    _setup(engine, cid)
    gr_number = _receive(engine, owner, quantity="30", rate="10.00")
    card = door.act(engine, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "300.00"}],
        "date": BILL_DATE, "goods_received": gr_number}, owner)
    assert card["kind"] == "card", card
    bill_number = door.approve(engine, card["card_id"], card["digest"], owner)["data"]["number"]
    out = door.act(engine, "cancel_bill", {"bill": bill_number}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "took_over_receipt", out
    assert bill_number in out["text"] and gr_number in out["text"], out
    assert _bill_row(engine, cid, bill_number)["status"] == "submitted"


def test_takeover_bill_takes_no_supplier_credit_and_changes_nothing(engine):
    owner = door.person(engine)
    cid = _company(engine)
    _setup(engine, cid)
    _add_tax(engine, owner)
    gr_number = _receive(engine, owner)
    bill_number = _record_taxed_takeover(engine, owner, gr_number)
    before = snapshot(engine)
    for line in ({"bill_line": 1, "quantity": "1"}, {"item": ITEM, "quantity": "1"}):
        out = door.act(engine, "record_supplier_credit", {"bill": bill_number, "lines": [line]}, owner)
        assert out["kind"] == "refusal", out
        assert out["code"] == "credit_line_no_item", out
        assert out["text"] == (f"{bill_number} took over goods receipt {gr_number}; its lines hold the goods of "
                               "that delivery, so they cannot be credited in ERPClaw yet."), out
    assert changes(before, snapshot(engine)) == {}
    assert _bill_row(engine, cid, bill_number)["status"] == "submitted"


def test_plain_bill_cancel_still_works(engine):
    owner = door.person(engine)
    cid = _company(engine)
    _setup(engine, cid)
    card = door.act(engine, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "250.00"}],
        "date": BILL_DATE}, owner)
    assert card["kind"] == "card", card
    bill_number = door.approve(engine, card["card_id"], card["digest"], owner)["data"]["number"]
    card = door.act(engine, "cancel_bill", {"bill": bill_number}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert _bill_row(engine, cid, bill_number)["status"] == "cancelled"


def test_taxed_takeover_lists_whole_open_amount_unpaid(engine):
    owner = door.person(engine)
    cid = _company(engine)
    _setup(engine, cid)
    _add_tax(engine, owner)
    gr_number = _receive(engine, owner)
    bill_number = _record_taxed_takeover(engine, owner, gr_number)
    out = door.act(engine, "list_bills", {}, owner)
    assert out["kind"] == "read", out
    assert gr_number not in out["text"] or bill_number in out["text"]
    line = _bill_line_text(out, bill_number)
    assert "1,012.00" in line, out
    assert "unpaid" in line and "partly paid" not in line, out
    amounts = {(a["what"], a["of"]): (a["value"], a["currency"]) for a in out["amounts"]}
    assert amounts[("invoice_total", bill_number)] == ("1012.00", "USD"), out
    assert amounts[("invoice_outstanding", bill_number)] == ("1012.00", "USD"), out
    assert "Submitted bills total 1,012.00 USD, still owed 1,012.00 USD" in out["text"], out


def test_taxed_takeover_lists_rest_and_partly_paid_after_part_payment(engine):
    owner = door.person(engine)
    cid = _company(engine)
    _setup(engine, cid)
    _add_tax(engine, owner)
    gr_number = _receive(engine, owner)
    bill_number = _record_taxed_takeover(engine, owner, gr_number)
    card = door.act(engine, "pay_supplier", {"supplier": SUPPLIER, "amount": "500.00"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    assert sum((r["outstanding"] for r in _open_payables(engine, cid)), Decimal("0")) == Decimal("512.00")
    out = door.act(engine, "list_bills", {}, owner)
    assert out["kind"] == "read", out
    line = _bill_line_text(out, bill_number)
    assert "512.00" in line, out
    assert "partly paid" in line, out
    amounts = {(a["what"], a["of"]): (a["value"], a["currency"]) for a in out["amounts"]}
    assert amounts[("invoice_outstanding", bill_number)] == ("512.00", "USD"), out


def test_untaxed_takeover_lists_as_before(engine):
    owner = door.person(engine)
    cid = _company(engine)
    _setup(engine, cid)
    gr_number = _receive(engine, owner, quantity="30", rate="10.00")
    card = door.act(engine, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "300.00"}],
        "date": BILL_DATE, "goods_received": gr_number}, owner)
    assert card["kind"] == "card", card
    bill_number = door.approve(engine, card["card_id"], card["digest"], owner)["data"]["number"]
    out = door.act(engine, "list_bills", {}, owner)
    assert out["kind"] == "read", out
    line = _bill_line_text(out, bill_number)
    assert "300.00" in line, out
    assert "unpaid" in line and "partly paid" not in line, out
    amounts = {(a["what"], a["of"]): (a["value"], a["currency"]) for a in out["amounts"]}
    assert amounts[("invoice_outstanding", bill_number)] == ("300.00", "USD"), out


def test_plain_bill_lists_as_before(engine):
    owner = door.person(engine)
    cid = _company(engine)
    _setup(engine, cid)
    card = door.act(engine, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "250.00"}],
        "date": BILL_DATE}, owner)
    assert card["kind"] == "card", card
    bill_number = door.approve(engine, card["card_id"], card["digest"], owner)["data"]["number"]
    out = door.act(engine, "list_bills", {}, owner)
    assert out["kind"] == "read", out
    line = _bill_line_text(out, bill_number)
    assert "250.00" in line, out
    assert "unpaid" in line, out
    amounts = {(a["what"], a["of"]): (a["value"], a["currency"]) for a in out["amounts"]}
    assert amounts[("invoice_outstanding", bill_number)] == ("250.00", "USD"), out
