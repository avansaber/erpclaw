"""Full export on fresh made-up books: one invoice, one bill, eleven CSVs in one ZIP."""
from __future__ import annotations

import csv
import io
import os
import stat
import zipfile
from datetime import date

import pytest
from sqlalchemy import func, select

from conftest import drop_everything, empty_books
from erpclaw_core import db, dialect, door, journal_export, setup
from erpclaw_core import models as m

TODAY = "2026-11-15"
NAMES = ["chart.csv", "journal.csv", "customers.csv", "suppliers.csv", "items.csv", "invoices.csv",
         "invoice_lines.csv", "payments.csv", "allocations.csv", "bills.csv", "stock.csv"]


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


def _post(eng, owner, action, fields):
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _scenario(eng, owner):
    _post(eng, owner, "add_customer", {"name": "Northwind Traders"})
    _post(eng, owner, "add_supplier", {"name": "City Power"})
    _post(eng, owner, "add_item", {"name": "Copper Wire", "price": "20.00"})
    _post(eng, owner, "add_item", {"name": "Steel Rod", "price": "10.00"})
    _post(eng, owner, "create_invoice", {"customer": "Northwind Traders", "items": [
        {"item": "Copper Wire", "quantity": "10"}, {"item": "Steel Rod", "quantity": "5"}]})
    _post(eng, owner, "record_bill", {"supplier": "City Power",
                                      "lines": [{"account": "Electricity", "amount": "250.00"}],
                                      "date": "2026-11-10", "due_date": "2026-12-10"})


def _table(text: str) -> list[list[str]]:
    return list(csv.reader(io.StringIO(text)))


def test_full_export_writes_eleven_csvs(books, tmp_path):
    eng, owner = books
    _scenario(eng, owner)
    with eng.connect() as conn:
        account_count = conn.execute(select(func.count()).select_from(m.account)).scalar_one()
        approvals_before = conn.execute(select(func.count()).select_from(m.approval)).scalar_one()
    read = door.act(eng, "export_books", {}, owner)
    assert read["kind"] == "read", read
    assert read["amounts"] == [] and read["source"] is None
    name = read["data"]["path"]
    assert name.startswith("books-2025-01-01-to-2026-11-15-") and name.endswith(".zip")
    assert "/" not in name
    path = db.data_root() / "exports" / name
    assert path.is_file()
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    with zipfile.ZipFile(path) as zf:
        assert zf.namelist() == NAMES
        bodies = {entry: zf.read(entry).decode("utf-8") for entry in zf.namelist()}
    # The chart holds every account.
    chart = _table(bodies["chart.csv"])
    assert chart[0] == ["number", "name", "root", "role", "group", "parent", "frozen"]
    assert len(chart) - 1 == account_count
    assert ["1100", "Bank", "asset", "bank", "false", "1000", "false"] in chart
    assert ["1000", "Assets", "asset", "", "true", "", "false"] in chart
    # The journal holds the 17 /export columns plus the 4 posting lines, exact spelling kept.
    journal = _table(bodies["journal.csv"])
    assert journal[0] == list(journal_export.HEADER)
    assert len(journal) - 1 == 4
    debits = {(row[6], row[9]) for row in journal[1:]}
    assert ("1200", "250.00") in debits and ("6200", "250.00") in debits
    # Byte-identical to /export for the same period.
    journal_path = tmp_path / "journal.csv"
    with eng.connect() as conn:
        journal_export.export_journal(conn, journal_path, from_date="2025-01-01", to_date=TODAY)
    assert journal_path.read_text() == bodies["journal.csv"]
    # Every other area's row count.
    assert read["data"]["files"] == [
        {"name": "chart.csv", "rows": account_count}, {"name": "journal.csv", "rows": 4},
        {"name": "customers.csv", "rows": 1}, {"name": "suppliers.csv", "rows": 1},
        {"name": "items.csv", "rows": 2}, {"name": "invoices.csv", "rows": 1},
        {"name": "invoice_lines.csv", "rows": 2}, {"name": "payments.csv", "rows": 0},
        {"name": "allocations.csv", "rows": 0}, {"name": "bills.csv", "rows": 1},
        {"name": "stock.csv", "rows": 0}]
    total = read["data"]["total_rows"]
    assert total == sum(entry["rows"] for entry in read["data"]["files"])
    where = (read["data"]["full_path"] + "." if dialect.is_sqlite(eng) else
             f"{name}. Download it from the exports page of the books server: /exports/{name}")
    assert read["text"] == f"Wrote 11 files, {total} rows, to {where}"
    # An export writes no books rows.
    with eng.connect() as conn:
        assert conn.execute(select(func.count()).select_from(m.approval)).scalar_one() == approvals_before


def test_full_export_document_rows(books):
    eng, owner = books
    _scenario(eng, owner)
    read = door.act(eng, "export_books", {}, owner)
    assert read["kind"] == "read", read
    with zipfile.ZipFile(db.data_root() / "exports" / read["data"]["path"]) as zf:
        bodies = {entry: zf.read(entry).decode("utf-8") for entry in zf.namelist()}
    invoices = _table(bodies["invoices.csv"])
    assert invoices[0] == ["number", "customer", "posting_date", "due_date", "currency", "total",
                           "outstanding", "status"]
    (number, customer, posting, due, currency, total, outstanding, status), = invoices[1:]
    assert (customer, posting, currency, total, outstanding, status) == (
        "Northwind Traders", TODAY, "USD", "250.00", "250.00", "submitted")
    assert number.startswith("INV-2026-") and date.fromisoformat(due) > date.fromisoformat(posting)
    lines = _table(bodies["invoice_lines.csv"])
    assert lines[0] == ["invoice", "line_no", "item", "quantity", "rate", "amount"]
    assert sorted(lines[1:]) == sorted([
        [number, "1", "Copper Wire", "10", "20.00", "200.00"],
        [number, "2", "Steel Rod", "5", "10.00", "50.00"]])
    bills = _table(bodies["bills.csv"])
    assert bills[0] == ["number", "supplier", "bill_date", "due_date", "currency", "total", "outstanding", "status"]
    assert bills[1:] == [["BILL-2026-00001", "City Power", "2026-11-10", "2026-12-10", "USD", "250.00",
                          "250.00", "submitted"]]
    customers = _table(bodies["customers.csv"])
    assert customers == [["name", "email", "city"], ["Northwind Traders", "", ""]]
    items = _table(bodies["items.csv"])
    assert items[0] == ["name", "unit", "standard_rate", "kind"]
    assert sorted(items[1:]) == [["Copper Wire", "each", "20.00", "service"],
                                 ["Steel Rod", "each", "10.00", "service"]]
    assert _table(bodies["payments.csv"]) == [["number", "customer", "posting_date", "currency", "amount",
                                               "unallocated", "method", "reference", "status"]]
    assert _table(bodies["stock.csv"]) == [["warehouse", "item", "quantity", "value"]]
