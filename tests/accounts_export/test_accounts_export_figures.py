"""export_books gives right data.

bills.csv keeps each bill's currency. With a past to_date every figure
(stock, outstanding, status) is as of that date, not today. invoices.csv
holds only posted invoices (no drafts), marks cancelled and credited ones, and
its posted total equals net sales.
"""
from __future__ import annotations

import csv
import io
import zipfile
from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m

TODAY = "2026-11-15"
BILLS_HEADER = ["number", "supplier", "bill_date", "due_date", "currency", "total", "outstanding", "status"]
BILLS_HEADER_HOME = ["number", "supplier", "bill_date", "due_date", "currency", "total", "outstanding", "status"]
INVOICES_HEADER = ["number", "customer", "posting_date", "due_date", "currency", "total", "outstanding", "status"]


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Export Test Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _post(eng, owner, action, fields, monkeypatch=None, day=None):
    if day is not None:
        monkeypatch.setenv("ERPCLAW_TODAY", day)
    try:
        card = door.act(eng, action, fields, owner)
        assert card["kind"] == "card", card
        posted = door.approve(eng, card["card_id"], card["digest"], owner)
        assert posted["kind"] == "posted", posted
        return posted
    finally:
        if day is not None:
            monkeypatch.setenv("ERPCLAW_TODAY", TODAY)


def _csvs(eng, owner, areas, to_date=None, from_date=None):
    fields: dict = {"areas": areas}
    if to_date is not None:
        fields["to_date"] = to_date
    if from_date is not None:
        fields["from_date"] = from_date
    read = door.act(eng, "export_books", fields, owner)
    assert read["kind"] == "read", read
    with zipfile.ZipFile(db.data_root() / "exports" / read["data"]["path"]) as zf:
        return {name: list(csv.reader(io.StringIO(zf.read(name).decode("utf-8"))))
                for name in zf.namelist()}


def _net_sales(eng):
    """Net sales in the books: the Sales account's credits less debits, less
    the sales returns account's debits less credits (one account when the chart
    has no returns role, as the sales plugin then posts returns to Sales)."""
    with eng.connect() as conn:
        accounts = [dict(r) for r in conn.execute(select(m.account)).mappings()]
        sales = next(a for a in accounts if a["number"] == "4100")
        returns = next((a for a in accounts if a["account_type"] == "sales_returns"), sales)
        lines = conn.execute(select(m.ledger_entry.c.account_id, m.ledger_entry.c.debit,
                                    m.ledger_entry.c.credit)).all()
    net = Decimal("0")
    for account_id, debit, credit in lines:
        if account_id == sales["id"]:
            net += credit - debit
        if returns["id"] != sales["id"] and account_id == returns["id"]:
            net -= debit - credit
    return format(net, "f")


def test_bills_csv_keeps_each_bill_currency(books):
    eng, owner = books
    _post(eng, owner, "add_supplier", {"name": "Berlin Supplier"})
    _post(eng, owner, "add_supplier", {"name": "City Power"})
    _post(eng, owner, "record_bill", {"supplier": "Berlin Supplier",
                                      "lines": [{"account": "Electricity", "amount": "800.00"}],
                                      "date": "2026-11-05", "due_date": "2026-12-05",
                                      "currency": "EUR", "rate": "1.085"})
    _post(eng, owner, "record_bill", {"supplier": "City Power",
                                      "lines": [{"account": "Electricity", "amount": "250.00"}],
                                      "date": "2026-11-10", "due_date": "2026-12-10"})
    bodies = _csvs(eng, owner, ["bills"])
    assert bodies["bills.csv"][0] == BILLS_HEADER
    assert bodies["bills.csv"][1:] == [
        ["BILL-2026-00001", "Berlin Supplier", "2026-11-05", "2026-12-05", "EUR", "800.00",
         "800.00", "submitted"],
        ["BILL-2026-00002", "City Power", "2026-11-10", "2026-12-10", "USD", "250.00",
         "250.00", "submitted"]]


def test_invoice_figures_as_of_past_to_date(books, monkeypatch):
    eng, owner = books
    _post(eng, owner, "add_customer", {"name": "Northwind Traders"})
    _post(eng, owner, "add_item", {"name": "Widget", "price": "100.00"})
    invoice = _post(eng, owner, "create_invoice", {"customer": "Northwind Traders", "items": [
        {"item": "Widget", "quantity": "5"}]}, monkeypatch, "2026-11-05")["data"]["number"]
    _post(eng, owner, "record_payment", {"invoice": invoice, "amount": "500.00", "date": "2026-11-10"})
    bodies = _csvs(eng, owner, ["invoices"], to_date="2026-11-07")
    assert bodies["invoices.csv"][0] == INVOICES_HEADER
    row, = [r for r in bodies["invoices.csv"][1:] if r[0] == invoice]
    assert row[4:] == ["USD", "500.00", "500.00", "submitted"]
    bodies = _csvs(eng, owner, ["invoices"])
    row, = [r for r in bodies["invoices.csv"][1:] if r[0] == invoice]
    assert row[4:] == ["USD", "500.00", "0.00", "paid"]


def test_invoice_payment_reversed_after_to_date(books, monkeypatch):
    eng, owner = books
    _post(eng, owner, "add_customer", {"name": "Northwind Traders"})
    _post(eng, owner, "add_item", {"name": "Widget", "price": "100.00"})
    invoice = _post(eng, owner, "create_invoice", {"customer": "Northwind Traders", "items": [
        {"item": "Widget", "quantity": "5"}]}, monkeypatch, "2026-11-05")["data"]["number"]
    payment = _post(eng, owner, "record_payment",
                    {"invoice": invoice, "amount": "250.00", "date": "2026-11-05"})["data"]["number"]
    _post(eng, owner, "reverse_payment", {"payment": payment, "date": "2026-11-12"})
    bodies = _csvs(eng, owner, ["invoices"], to_date="2026-11-07")
    row, = [r for r in bodies["invoices.csv"][1:] if r[0] == invoice]
    assert row[4:] == ["USD", "500.00", "250.00", "partly_paid"]
    bodies = _csvs(eng, owner, ["invoices"])
    row, = [r for r in bodies["invoices.csv"][1:] if r[0] == invoice]
    assert row[4:] == ["USD", "500.00", "500.00", "submitted"]


def test_bill_figures_as_of_past_to_date(books):
    eng, owner = books
    _post(eng, owner, "add_supplier", {"name": "City Power"})
    _post(eng, owner, "record_bill", {"supplier": "City Power",
                                      "lines": [{"account": "Electricity", "amount": "250.00"}],
                                      "date": "2026-11-05", "due_date": "2026-12-05"})
    _post(eng, owner, "pay_supplier", {"supplier": "City Power", "amount": "250.00",
                                       "date": "2026-11-10"})
    bodies = _csvs(eng, owner, ["bills"], to_date="2026-11-07")
    assert bodies["bills.csv"][0] == BILLS_HEADER_HOME
    assert bodies["bills.csv"][1:] == [
        ["BILL-2026-00001", "City Power", "2026-11-05", "2026-12-05", "USD", "250.00",
         "250.00", "submitted"]]
    bodies = _csvs(eng, owner, ["bills"])
    assert bodies["bills.csv"][0] == BILLS_HEADER_HOME
    assert bodies["bills.csv"][1:] == [
        ["BILL-2026-00001", "City Power", "2026-11-05", "2026-12-05", "USD", "250.00",
         "0.00", "submitted"]]


def test_stock_as_of_past_to_date(books, monkeypatch):
    eng, owner = books
    _post(eng, owner, "add_customer", {"name": "Northwind Traders"})
    _post(eng, owner, "add_item", {"name": "Copper Wire", "price": "20.00", "kind": "stock",
                                   "valuation_method": "fifo"})
    _post(eng, owner, "record_opening_stock", {"lines": [
        {"item": "Copper Wire", "warehouse": "Main Warehouse", "quantity": "60", "rate": "18.00"}]})
    _post(eng, owner, "create_invoice", {"customer": "Northwind Traders", "items": [
        {"item": "Copper Wire", "quantity": "20"}]}, monkeypatch, "2026-11-10")
    bodies = _csvs(eng, owner, ["stock"], to_date="2026-11-07")
    assert bodies["stock.csv"] == [
        ["warehouse", "item", "quantity", "value"],
        ["Main Warehouse", "Copper Wire", "60", "1080.00"]]
    bodies = _csvs(eng, owner, ["stock"])
    assert bodies["stock.csv"] == [
        ["warehouse", "item", "quantity", "value"],
        ["Main Warehouse", "Copper Wire", "40", "720.00"]]


def test_cancel_and_credit_after_to_date_stay_open_at_that_date(books, monkeypatch):
    eng, owner = books
    _post(eng, owner, "add_customer", {"name": "Northwind Traders"})
    _post(eng, owner, "add_item", {"name": "Widget", "price": "100.00"})
    cancelled = _post(eng, owner, "create_invoice", {"customer": "Northwind Traders", "items": [
        {"item": "Widget", "quantity": "5"}]}, monkeypatch, "2026-11-05")["data"]["number"]
    credited = _post(eng, owner, "create_invoice", {"customer": "Northwind Traders", "items": [
        {"item": "Widget", "quantity": "4"}]}, monkeypatch, "2026-11-05")["data"]["number"]
    _post(eng, owner, "cancel_invoice", {"invoice": cancelled, "date": "2026-11-12"})
    _post(eng, owner, "create_credit_note",
           {"invoice": credited, "everything": True, "date": "2026-11-12"})
    bodies = _csvs(eng, owner, ["invoices"], to_date="2026-11-07")
    rows = {r[0]: r for r in bodies["invoices.csv"][1:]}
    assert rows[cancelled][4:] == ["USD", "500.00", "500.00", "submitted"]
    assert rows[credited][4:] == ["USD", "400.00", "400.00", "submitted"]
    bodies = _csvs(eng, owner, ["invoices"])
    rows = {r[0]: r for r in bodies["invoices.csv"][1:]}
    assert rows[cancelled][4:] == ["USD", "0.00", "0.00", "cancelled"]
    assert rows[credited][4:] == ["USD", "0.00", "0.00", "credited"]


def test_invoices_csv_posted_only_and_total_is_net_sales(books, monkeypatch):
    eng, owner = books
    _post(eng, owner, "add_customer", {"name": "Northwind Traders"})
    _post(eng, owner, "add_item", {"name": "Widget", "price": "100.00"})
    first = _post(eng, owner, "create_invoice", {"customer": "Northwind Traders", "items": [
        {"item": "Widget", "quantity": "10"}]}, monkeypatch, "2026-11-05")["data"]["number"]
    gone = _post(eng, owner, "create_invoice", {"customer": "Northwind Traders", "items": [
        {"item": "Widget", "quantity": "3"}]}, monkeypatch, "2026-11-05")["data"]["number"]
    _post(eng, owner, "create_invoice", {"customer": "Northwind Traders", "items": [
        {"item": "Widget", "quantity": "1"}], "submit": False}, monkeypatch, "2026-11-05")
    full = _post(eng, owner, "create_invoice", {"customer": "Northwind Traders", "items": [
        {"item": "Widget", "quantity": "1"}]}, monkeypatch, "2026-11-05")["data"]["number"]
    _post(eng, owner, "create_credit_note",
           {"invoice": first, "items": [{"item": "Widget", "quantity": "2"}], "date": "2026-11-06"})
    _post(eng, owner, "cancel_invoice", {"invoice": gone, "date": "2026-11-06"})
    _post(eng, owner, "create_credit_note",
           {"invoice": full, "everything": True, "date": "2026-11-06"})
    bodies = _csvs(eng, owner, ["invoices"])
    assert bodies["invoices.csv"][0] == INVOICES_HEADER
    rows = {r[0]: r for r in bodies["invoices.csv"][1:]}
    assert len(rows) == 3
    assert rows[first][4:] == ["USD", "800.00", "800.00", "submitted"]
    assert rows[gone][4:] == ["USD", "0.00", "0.00", "cancelled"]
    assert rows[full][4:] == ["USD", "0.00", "0.00", "credited"]
    total = sum((Decimal(r[5]) for r in rows.values()), Decimal("0"))
    assert total == Decimal("800.00")
    assert _net_sales(eng) == "800.00"


def test_bills_csv_still_lists_drafts(books):
    eng, owner = books
    _post(eng, owner, "add_supplier", {"name": "City Power"})
    _post(eng, owner, "record_bill", {"supplier": "City Power",
                                      "lines": [{"account": "Phone", "amount": "100.00"}],
                                      "date": "2026-11-12", "due_date": "2026-12-12",
                                      "submit": False})
    bodies = _csvs(eng, owner, ["bills"])
    assert bodies["bills.csv"][0] == BILLS_HEADER_HOME
    assert bodies["bills.csv"][1:] == [
        ["BILL-2026-00001", "City Power", "2026-11-12", "2026-12-12", "USD", "100.00",
         "0.00", "draft"]]
