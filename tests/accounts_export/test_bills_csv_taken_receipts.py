"""The bills export counts what a bill that took over a goods receipt's payable still owes.

A goods receipt still owed opens a payable item of its own. A bill that names the receipt takes that item
over: the item keeps its own amount and its receipt's source, and only its number becomes the bill's. A taxed
bill opens a second item for its tax. The bill owes, on the end date, each of its items' amounts less the
payments and credits that stood against that item then. Every bill keeps one row and its own status.
"""
from __future__ import annotations

import csv
import io
import zipfile

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup

ORDER_DAY = "2026-11-01"
TODAY = "2026-11-15"
SUPPLIER = "City Power"
ITEM = "Copper Rod"
SERVICE = "Freight"
HEADER = ["number", "supplier", "bill_date", "due_date", "currency", "total", "outstanding", "status"]


def _approve(eng, owner, action, fields):
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", (action, card)
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", (action, posted)
    return posted


def _made_books(monkeypatch, day, service=False):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _approve(eng, owner, "set_up_company", {
            "name": "Taken Receipts Co", "currency": "USD", "fiscal_year_start_month": 1,
            "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"})
        _approve(eng, owner, "add_supplier", {"name": SUPPLIER})
        _approve(eng, owner, "add_item", {"name": ITEM, "unit": "each", "price": "10.00", "kind": "stock",
                                          "valuation_method": "fifo", "warehouse": "Main Warehouse"})
        if service:
            _approve(eng, owner, "add_item", {"name": SERVICE, "price": "100.00", "unit": "each",
                                              "kind": "service"})
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


@pytest.fixture
def books(monkeypatch):
    yield from _made_books(monkeypatch, TODAY)


@pytest.fixture
def credit_books(monkeypatch):
    yield from _made_books(monkeypatch, ORDER_DAY, service=True)


def _receive(eng, owner, quantity, day="2026-11-02") -> str:
    return _approve(eng, owner, "record_goods_received", {
        "supplier": SUPPLIER, "lines": [{"item": ITEM, "quantity": quantity, "rate": "10.00"}],
        "date": day, "settlement": "still_owed"})["data"]["number"]


def _bill(eng, owner, receipt, amount, day, due, taxes=None) -> str:
    line = {"account": "Electricity", "amount": amount}
    if taxes is not None:
        line["taxes"] = taxes
    return _approve(eng, owner, "record_bill", {
        "supplier": SUPPLIER, "lines": [line],
        "date": day, "due_date": due, "goods_received": receipt})["data"]["number"]


def _pay(eng, owner, amount, day) -> None:
    _approve(eng, owner, "pay_supplier", {"supplier": SUPPLIER, "amount": amount, "date": day})


def _export(eng, owner, to_date=None):
    fields = {"areas": ["bills"]}
    if to_date is not None:
        fields["to_date"] = to_date
    read = door.act(eng, "export_books", fields, owner)
    assert read["kind"] == "read", read
    with zipfile.ZipFile(db.data_root() / "exports" / read["data"]["path"]) as zf:
        body = zf.read("bills.csv").decode("utf-8")
    rows = list(csv.reader(io.StringIO(body)))
    assert rows[0] == HEADER
    return read, rows[1:]


def _owed(eng, owner, to_date=None):
    return [(r[0], r[6], r[7]) for r in _export(eng, owner, to_date)[1]]


def _payables(eng, owner) -> str:
    read = door.act(eng, "get_metric", {"metric": "payables"}, owner)
    assert read["kind"] == "read", read
    return read["data"]["value"]


def test_a_bill_that_took_over_a_receipt_owes_its_total_less_payments(books):
    eng, owner = books
    receipt = _receive(eng, owner, "30")
    number = _bill(eng, owner, receipt, "300.00", "2026-11-03", "2026-12-03")
    assert number == "BILL-2026-00001"
    _pay(eng, owner, "120.00", "2026-11-05")
    read, rows = _export(eng, owner)
    assert read["data"]["files"] == [{"name": "bills.csv", "rows": 1}]
    assert rows == [[number, SUPPLIER, "2026-11-03", "2026-12-03", "USD", "300.00", "180.00", "submitted"]]
    assert _payables(eng, owner) == "180.00"
    assert _owed(eng, owner, "2026-11-04") == [(number, "300.00", "submitted")]
    _pay(eng, owner, "180.00", "2026-11-06")
    assert _owed(eng, owner) == [(number, "0.00", "submitted")]


def test_a_taxed_takeover_counts_payments_on_both_items(books):
    eng, owner = books
    _approve(eng, owner, "add_tax_rate", {"name": "INPUT10", "kind": "purchase", "rate": "10"})
    receipt = _receive(eng, owner, "92")
    number = _bill(eng, owner, receipt, "920.00", "2026-11-03", "2026-12-03", taxes=["INPUT10"])
    _pay(eng, owner, "500.00", "2026-11-05")
    read, rows = _export(eng, owner)
    assert read["data"]["files"] == [{"name": "bills.csv", "rows": 1}]
    assert [(r[0], r[5], r[6], r[7]) for r in rows] == [(number, "1012.00", "512.00", "submitted")]
    _pay(eng, owner, "512.00", "2026-11-06")
    assert _owed(eng, owner) == [(number, "0.00", "submitted")]


def test_a_receipt_paid_in_part_before_its_bill(books):
    eng, owner = books
    receipt = _receive(eng, owner, "30")
    _pay(eng, owner, "100.00", "2026-11-03")
    number = _bill(eng, owner, receipt, "200.00", "2026-11-04", "2026-12-04")
    rows = _export(eng, owner)[1]
    assert [(r[0], r[5], r[6], r[7]) for r in rows] == [(number, "200.00", "200.00", "submitted")]
    _pay(eng, owner, "50.00", "2026-11-06")
    assert _owed(eng, owner) == [(number, "150.00", "submitted")]
    assert _owed(eng, owner, "2026-11-05") == [(number, "200.00", "submitted")]


def test_a_credit_that_spills_onto_a_taken_receipt(credit_books, monkeypatch):
    eng, owner = credit_books
    order = _approve(eng, owner, "create_purchase_order", {
        "supplier": SUPPLIER, "delivery_date": "2026-11-20",
        "lines": [{"item": SERVICE, "quantity": "10", "rate": "100.00",
                   "account": "Electricity"}]})["data"]["number"]
    first = _approve(eng, owner, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"item": SERVICE, "quantity": "10", "order": order}]})["data"]["number"]
    assert first == "BILL-2026-00001"
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    receipt = _receive(eng, owner, "30")
    second = _bill(eng, owner, receipt, "300.00", "2026-11-03", "2026-12-03")
    assert second == "BILL-2026-00002"
    _pay(eng, owner, "900.00", "2026-11-05")
    _approve(eng, owner, "record_supplier_credit", {
        "bill": first, "lines": [{"item": SERVICE, "quantity": "2"}], "date": "2026-11-10"})
    assert _owed(eng, owner) == [(first, "0.00", "submitted"), (second, "200.00", "submitted")]
    assert _payables(eng, owner) == "200.00"
    assert _owed(eng, owner, "2026-11-07") == [(first, "100.00", "submitted"), (second, "300.00", "submitted")]
