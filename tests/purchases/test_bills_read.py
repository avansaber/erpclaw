"""Cancelled and deleted bills everywhere bills are read; bill_unknown gives choices.

A cancelled bill lists as cancelled, owes 0.00, stays out of totals and out of paid/open.
The bills export owes 0.00 once the reversal is dated on or before the end date.
Rule 8: find_bill gives choices for a short number fitting two bills, else the newest bills.
A bill that took over a goods receipt refuses cancel naming the receipt; cancel and delete
run as the runtime database role.
"""
from __future__ import annotations

import csv
import io
import zipfile

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m

TODAY = "2026-11-17"
SUPPLIER = "City Power"
BILL_DATE = "2026-11-10"
DUE_DATE = "2026-12-10"


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Bill Test Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        card = door.act(eng, "add_supplier", {"name": SUPPLIER}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _record(eng, owner, amount="300.00", submit=True, bill_date=BILL_DATE, due_date=DUE_DATE):
    card = door.act(eng, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "Electricity", "amount": amount}],
        "date": bill_date, "due_date": due_date, "submit": submit}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted["data"]["number"]


def _cancel(eng, owner, number, date=None):
    fields = {"bill": number}
    if date is not None:
        fields["date"] = date
    card = door.act(eng, "cancel_bill", fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def test_cancelled_lists_as_cancelled_and_out_of_totals(books):
    eng, owner = books
    cancelled = _record(eng, owner, amount="300.00", submit=True)
    unpaid = _record(eng, owner, amount="250.00", submit=True)
    draft = _record(eng, owner, amount="89.50", submit=False)
    _cancel(eng, owner, cancelled)
    out = door.act(eng, "list_bills", {"status": "all"}, owner)
    assert out["kind"] == "read", out
    assert out["data"]["count"] == 3, out
    assert cancelled in out["text"] and unpaid in out["text"] and draft in out["text"], out
    assert "cancelled" in out["text"], out
    assert "unpaid" in out["text"], out
    assert "draft" in out["text"], out
    assert "Submitted bills total 250.00 USD, still owed 250.00 USD" in out["text"], out
    cancelled_line = next(line for line in out["text"].splitlines() if cancelled in line)
    assert "outstanding       0.00" in cancelled_line and "cancelled" in cancelled_line, out


def test_cancelled_left_out_of_paid_and_open_filters(books):
    eng, owner = books
    cancelled = _record(eng, owner, amount="300.00", submit=True)
    unpaid = _record(eng, owner, amount="250.00", submit=True)
    _cancel(eng, owner, cancelled)
    opened = door.act(eng, "list_bills", {"status": "open"}, owner)
    assert opened["kind"] == "read", opened
    assert unpaid in opened["text"] and cancelled not in opened["text"], opened
    paid = door.act(eng, "list_bills", {"status": "paid"}, owner)
    assert paid["kind"] == "read", paid
    assert cancelled not in paid["text"], paid
    only = door.act(eng, "list_bills", {"status": "cancelled"}, owner)
    assert only["kind"] == "read", only
    assert only["data"]["count"] == 1, only
    assert cancelled in only["text"] and unpaid not in only["text"], only
    everything = door.act(eng, "list_bills", {"status": "all"}, owner)
    assert cancelled in everything["text"], everything


def _export_bills(eng, owner, to_date):
    read = door.act(eng, "export_books", {
        "areas": ["bills"], "from_date": "2026-11-01", "to_date": to_date}, owner)
    assert read["kind"] == "read", read
    with zipfile.ZipFile(db.data_root() / "exports" / read["data"]["path"]) as zf:
        body = zf.read("bills.csv").decode("utf-8")
    return list(csv.reader(io.StringIO(body)))


def test_bills_export_owed_zero_after_reversal(books):
    eng, owner = books
    number = _record(eng, owner, amount="300.00", submit=True)
    _cancel(eng, owner, number, date="2026-11-15")
    before = _export_bills(eng, owner, "2026-11-14")
    assert before[1][0] == number, before
    assert before[1][6] == "300.00" and before[1][7] == "cancelled", before
    after = _export_bills(eng, owner, "2026-11-16")
    assert after[1][0] == number, after
    assert after[1][6] == "0.00" and after[1][7] == "cancelled", after


def _record_dated(eng, owner, bill_date, amount="100.00"):
    card = door.act(eng, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "Electricity", "amount": amount}],
        "date": bill_date, "due_date": "2026-12-10", "submit": True}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted["data"]["number"]


def test_find_bill_short_fits_two_gives_both_as_choices(books):
    eng, owner = books
    for day in ("2025-11-10", "2025-11-11", "2025-11-12"):
        _record(eng, owner, amount="100.00", submit=False, bill_date=day)
    for day in ("2026-11-10", "2026-11-11", "2026-11-12"):
        _record(eng, owner, amount="100.00", submit=False, bill_date=day)
    out = door.act(eng, "submit_bill", {"bill": "3"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "bill_unknown", out
    assert out["field"] == "bill", out
    refs = sorted(choice["fields"]["bill"] for choice in out["choices"])
    assert refs == ["BILL-2025-00003", "BILL-2026-00003"], out
    for choice in out["choices"]:
        assert "BILL-" in choice["label"] and SUPPLIER in choice["label"], out
        assert "100.00" in choice["label"], out


def test_find_bill_unknown_gives_newest_bills(books):
    eng, owner = books
    first = _record_dated(eng, owner, "2025-11-10", amount="111.00")
    second = _record_dated(eng, owner, BILL_DATE, amount="222.00")
    _record(eng, owner, amount="333.00", submit=False, bill_date="2026-11-11")
    out = door.act(eng, "cancel_bill", {"bill": "BILL-9999"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "bill_unknown", out
    assert out["field"] == "bill", out
    assert len(out["choices"]) == 2, out
    refs = [choice["fields"]["bill"] for choice in out["choices"]]
    assert refs == [second, first], out
    assert all(SUPPLIER in choice["label"] for choice in out["choices"]), out


def test_find_bill_no_bills_says_so(books):
    eng, owner = books
    out = door.act(eng, "submit_bill", {"bill": "BILL-2026-00001"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "bill_unknown", out
    assert out["choices"] == [], out
    assert "no draft bills" in out["text"].lower(), out


def test_cancel_bill_that_took_over_receipt_names_it(engine):
    from erpclaw_core.common import company_ctx, new_id
    from erpclaw_stock import service as stock

    owner = door.person(engine)
    with engine.connect() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
    with engine.begin() as conn:
        stock.create_warehouse(company_ctx(conn, company_id=cid), "Main Warehouse", None, default=True)
        iid = new_id()
        conn.execute(m.item.insert().values(id=iid, company_id=cid, name="Copper Rod",
                                            unit="unit", standard_rate="10.00"))
        stock.make_stock_item(company_ctx(conn, company_id=cid), iid, "moving_average", None)
        conn.execute(m.party.insert().values(id=new_id(), company_id=cid, kind="supplier",
                                             name="Copperline Metals"))
    card = door.act(engine, "record_goods_received", {
        "supplier": "Copperline Metals",
        "lines": [{"item": "Copper Rod", "quantity": "30", "rate": "10.00"}],
        "date": "2026-10-20", "settlement": "still_owed"}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    gr_number = posted["data"]["number"]
    card = door.act(engine, "record_bill", {
        "supplier": "Copperline Metals",
        "lines": [{"account": "Electricity", "amount": "300.00"}],
        "date": "2026-10-21", "goods_received": gr_number}, owner)
    assert card["kind"] == "card", card
    bill_number = door.approve(engine, card["card_id"], card["digest"], owner)["data"]["number"]
    out = door.act(engine, "cancel_bill", {"bill": bill_number}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "took_over_receipt", out
    assert bill_number in out["text"] and gr_number in out["text"], out
    assert "no posting of its own" in out["text"], out


def test_cancel_and_delete_run_as_runtime_role(engine, runtime_login):
    from erpclaw_core.db import make_engine

    rt = make_engine(runtime_login)
    try:
        owner = door.person(rt)
        card = door.act(rt, "add_supplier", {"name": "RT Supplier"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(rt, card["card_id"], card["digest"], owner)["kind"] == "posted"
        card = door.act(rt, "add_tax_rate", {"name": "RTTAX", "kind": "purchase", "rate": "6"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(rt, card["card_id"], card["digest"], owner)["kind"] == "posted"
        card = door.act(rt, "record_bill", {
            "supplier": "RT Supplier",
            "lines": [{"account": "Electricity", "amount": "100.00"}]}, owner)
        assert card["kind"] == "card", card
        submitted = door.approve(rt, card["card_id"], card["digest"], owner)["data"]["number"]
        card = door.act(rt, "cancel_bill", {"bill": submitted}, owner)
        assert card["kind"] == "card", card
        assert door.approve(rt, card["card_id"], card["digest"], owner)["kind"] == "posted"
        card = door.act(rt, "record_bill", {
            "supplier": "RT Supplier",
            "lines": [{"account": "Electricity", "amount": "50.00", "taxes": ["RTTAX"]}],
            "submit": False}, owner)
        assert card["kind"] == "card", card
        draft = door.approve(rt, card["card_id"], card["digest"], owner)["data"]["number"]
        card = door.act(rt, "delete_draft_bill", {"bill": draft}, owner)
        assert card["kind"] == "card", card
        assert door.approve(rt, card["card_id"], card["digest"], owner)["kind"] == "posted"
        from erpclaw_core.db import metadata

        line, link = metadata.tables["tax_line"], metadata.tables["tax_line_tax"]
        with engine.connect() as conn:
            assert conn.execute(select(line.c.id).where(
                line.c.voucher_type == "supplier_bill")).first() is None
            assert conn.execute(select(link.c.id)).first() is None
    finally:
        rt.dispose()
