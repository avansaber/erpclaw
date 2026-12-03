"""Batches and opening postings shared by the move-in closing tests.

Each test writes what the imports leave: the committed batches through
the frame's record, and one opening voucher with the per-account totals the
posting files leave. Each
file is held, read back by name, and its map checked against the held
header before the batch is recorded. The figures asserted are the owner
move's own.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from conftest import drop_everything, empty_books
from sqlalchemy import select

from erpclaw_core import db, door, ledger, setup
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx

from erpclaw_move_in import batches
from erpclaw_move_in.column_map import TEXT, Field, check_map
from erpclaw_move_in.csv_file import parse_csv
from erpclaw_move_in.held import held_file
from move_in_support import hold_csv

START = date(2026, 1, 1)

CUSTOMERS_CSV = """Customer,Email,City,Old ID
Acme Corporation,ap@acme.example,Austin,C-001
Hooli,hello@hooli.example,,C-002
Wayne Enterprises,,,C-003
"""
SUPPLIERS_CSV = """Supplier,Email,City,Old ID
Initech Supply,billing@initech.example,Denver,V-001
Pied Piper Parts,,,V-002
"""
ITEMS_CSV = """Item,Price,Unit,Kind,Valuation,Warehouse,Old ID
Copper Wire,28.00,each,stock,fifo,Main Warehouse,I-001
Fitting Service,90.00,hour,service,,,I-002
Motor Housing Unit,120.00,each,stock,moving_average,Main Warehouse,I-003
"""
INVOICES_CSV = """Cust,Old,Orig,Due,Amt
Acme Corporation,QB-101,2025-12-18,2026-01-17,1200.00
Hooli,QB-102,2025-11-20,2025-12-20,450.00
Acme Corporation,QB-103,2025-12-28,2026-01-27,800.50
"""
BILLS_CSV = """supplier,old_number,original_date,due_date,open_amount
Initech Supply,B-771,2025-12-15,2026-01-14,860.00
Pied Piper Parts,B-772,2025-12-22,2026-01-21,220.75
"""
STOCK_CSV = """Item,Warehouse,Qty,Rate
Copper Wire,Main Warehouse,100,15.00
"""
TB_CSV = """Account,Debit,Credit
1100,20000.00,
1200,2450.50,
1300,1500.00,
2100,,1080.75
3900,,22869.75
"""

CUSTOMERS_MAP = {"Customer": "customer", "Email": "email", "City": "city", "Old ID": "old_id"}
SUPPLIERS_MAP = {"Supplier": "supplier", "Email": "email", "City": "city", "Old ID": "old_id"}
ITEMS_MAP = {"Item": "item", "Price": "price", "Unit": "unit", "Kind": "kind",
             "Valuation": "valuation", "Warehouse": "warehouse", "Old ID": "old_id"}
INVOICES_MAP = {"Cust": "customer", "Old": "old_number", "Orig": "original_date",
                "Due": "due_date", "Amt": "open_amount"}
BILLS_MAP = {"supplier": "supplier", "old_number": "old_number", "original_date": "original_date",
             "due_date": "due_date", "open_amount": "open_amount"}
STOCK_MAP = {"Item": "item", "Warehouse": "warehouse", "Qty": "quantity", "Rate": "rate"}
BALANCES_MAP = {"Account": "account", "Debit": "debit", "Credit": "credit"}
BALANCES_MAP_LOWER = {"account": "account", "debit": "debit", "credit": "credit"}


def _fields(*names: str, optional: tuple[str, ...] = ()) -> dict[str, Field]:
    return {name: Field(name, TEXT, required=name not in optional) for name in names}


# The fields each test file maps; the map check reads names only.
FIELDS = {
    "customers": _fields("customer", "email", "city", "old_id", optional=("email", "city")),
    "suppliers": _fields("supplier", "email", "city", "old_id", optional=("email", "city")),
    "items": _fields("item", "price", "unit", "kind", "valuation", "warehouse", "old_id",
                     optional=("unit", "valuation", "warehouse")),
    "open_invoices": _fields("customer", "old_number", "original_date", "due_date",
                             "open_amount"),
    "open_bills": _fields("supplier", "old_number", "original_date", "due_date",
                          "open_amount"),
    "stock": _fields("item", "warehouse", "quantity", "rate"),
    "balances": _fields("account", "debit", "credit"),
}

CUSTOMER_ROWS = [
    {"row_no": 2, "old_ref": "C-001", "local_kind": "customer", "label": "Acme Corporation"},
    {"row_no": 3, "old_ref": "C-002", "local_kind": "customer", "label": "Hooli"},
    {"row_no": 4, "old_ref": "C-003", "local_kind": "customer", "label": "Wayne Enterprises"}]
SUPPLIER_ROWS = [
    {"row_no": 2, "old_ref": "V-001", "local_kind": "supplier", "label": "Initech Supply"},
    {"row_no": 3, "old_ref": "V-002", "local_kind": "supplier", "label": "Pied Piper Parts"}]
ITEM_ROWS = [
    {"row_no": 2, "old_ref": "I-001", "local_kind": "item", "label": "Copper Wire"},
    {"row_no": 3, "old_ref": "I-002", "local_kind": "item", "label": "Fitting Service"},
    {"row_no": 4, "old_ref": "I-003", "local_kind": "item", "label": "Motor Housing Unit"}]
INVOICE_ROWS = [
    {"row_no": 2, "old_ref": "QB-101", "local_kind": "invoice", "label": "Acme Corporation"},
    {"row_no": 3, "old_ref": "QB-102", "local_kind": "invoice", "label": "Hooli"},
    {"row_no": 4, "old_ref": "QB-103", "local_kind": "invoice", "label": "Acme Corporation"}]
BILL_ROWS = [
    {"row_no": 2, "old_ref": "B-771", "local_kind": "bill", "label": "Initech Supply"},
    {"row_no": 3, "old_ref": "B-772", "local_kind": "bill", "label": "Pied Piper Parts"}]
STOCK_ROWS = [
    {"row_no": 2, "old_ref": "S-001", "local_kind": "stock", "label": "Copper Wire"}]


@pytest.fixture
def move_books(monkeypatch):
    """Harborlight Trading, books starting 2026-01-01, today 2026-02-15."""
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-02-15")
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Harborlight Trading", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2026-01-01"}, owner)
        assert card["kind"] == "card", card
        posted = door.approve(eng, card["card_id"], card["digest"], owner)
        assert posted["kind"] == "posted", posted
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def record_batch(eng, kind: str, name: str, text: str, column_map: dict,
                 rows: list[dict], person: str = "owner", **totals) -> int:
    """Hold one CSV, check its map against the held header, and record its
    committed batch; returns the batch number."""
    hold_csv(eng, person, name, text.encode("utf-8"))
    with eng.begin() as conn:
        ctx = company_ctx(conn, actor=person)
        held = held_file(ctx, name)
        check_map(FIELDS[kind], parse_csv(held).header, column_map)
        return batches.record(ctx, kind, held, "spreadsheet", column_map, rows, **totals)


def _account_ids(eng) -> dict[str, str]:
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        return {number: ledger.account_by_number(ctx, number)["id"]
                for number in ("1100", "1200", "1300", "1910", "2100", "3900",
                               "4100", "6100")}


def record_balances(eng, name: str, text: str, entries: list[tuple],
                    person: str = "owner", *, column_map: dict, **totals) -> int:
    """Record the balances batch: entries are (number, debit, credit, role)."""
    ids = _account_ids(eng)
    rows = [{"row_no": no, "local_kind": "account", "local_id": ids[number],
             "label": number, "account_id": ids[number], "debit": debit,
             "credit": credit, "row_role": role}
            for no, (number, debit, credit, role) in
            enumerate(entries, start=2)]
    return record_batch(eng, "balances", name, text, column_map, rows, person, **totals)


def post_opening(eng, voucher_id: str, legs: list[tuple[str, str, str]]) -> None:
    """Post one opening voucher on the books' start: (number, debit, credit)."""
    ids = _account_ids(eng)
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        ledger.post(ctx, START, "opening", voucher_id,
                    [ledger.Line(ids[number], debit=Decimal(debit), credit=Decimal(credit))
                     for number, debit, credit in legs],
                    memo="Move-in test opening")


def add_parties(eng, owner) -> None:
    """Add the move's customers and suppliers through their own cards."""
    for name, email, city in [("Acme Corporation", "ap@acme.example", "Austin"),
                             ("Hooli", "hello@hooli.example", None),
                             ("Wayne Enterprises", None, None)]:
        fields = {"name": name}
        if email is not None:
            fields["email"] = email
        if city is not None:
            fields["city"] = city
        card = door.act(eng, "add_customer", fields, owner)
        assert card["kind"] == "card", card
        posted = door.approve(eng, card["card_id"], card["digest"], owner)
        assert posted["kind"] == "posted", posted
    for name, email, city in [("Initech Supply", "billing@initech.example", "Denver"),
                             ("Pied Piper Parts", None, None)]:
        fields = {"name": name}
        if email is not None:
            fields["email"] = email
        if city is not None:
            fields["city"] = city
        card = door.act(eng, "add_supplier", fields, owner)
        assert card["kind"] == "card", card
        posted = door.approve(eng, card["card_id"], card["digest"], owner)
        assert posted["kind"] == "posted", posted


def post_open_items(eng, invoices: list[tuple[str, str, str]],
                    bills: list[tuple[str, str, str]]) -> None:
    """Post the open items' legs on the books' start, shaped as the opening-mode
    documents post them: Dr 1200 with the customer / Cr 1910, Dr 1910 / Cr 2100
    with the supplier. Invoices and bills are (party, amount, voucher id)."""
    ids = _account_ids(eng)
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        parties = {row["name"]: row["id"]
                   for row in conn.execute(select(m.party).where(
                       m.party.c.company_id == ctx.company_id)).mappings()}
        for customer, amount, voucher_id in invoices:
            ledger.post(ctx, START, "sales_invoice", voucher_id, [
                ledger.Line(ids["1200"], debit=Decimal(amount),
                            party_id=parties[customer]),
                ledger.Line(ids["1910"], credit=Decimal(amount))],
                memo="Move-in test open invoice")
        for supplier, amount, voucher_id in bills:
            ledger.post(ctx, START, "supplier_bill", voucher_id, [
                ledger.Line(ids["1910"], debit=Decimal(amount)),
                ledger.Line(ids["2100"], credit=Decimal(amount),
                            party_id=parties[supplier])],
                memo="Move-in test open bill")


def card_amounts(card, label: str) -> list:
    out: list = []
    for row in card["rows"]:
        if row["label"] == label:
            out.extend(row["amounts"])
    return out


def books_amounts(card) -> list:
    return [entry["amount"] for entry in card["books"] if entry["amount"] is not None]


def verify(eng, owner):
    read = door.act(eng, "movein_verify", {}, owner)
    assert read["kind"] == "read", read
    return read
