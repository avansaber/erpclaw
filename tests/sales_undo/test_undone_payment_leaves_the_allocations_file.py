"""An undone payment leaves the allocations file of the books export: the file lists only the payments that still
stand, and a new payment for the same invoice is listed alone.

On the demo books (Stark Manufacturing, USD), through the door, for Hooli, whose demo history is all settled and
has no payment in November 2026. Every expected figure is worked by hand: an invoice of 5 x Motor Housing Unit at
100.00 is 500.00; a payment of 500.00 for it leaves 0.00 owed; that payment undone, the invoice owes 500.00 again;
a new payment of 500.00 leaves 0.00 owed again.
"""
from __future__ import annotations

import csv
import io
import zipfile
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import db, door
from erpclaw_sales import tables as t

CUSTOMER = "Hooli"
PERIOD = {"from_date": "2026-11-01", "to_date": "2026-11-15"}


def _card(eng, owner, action, fields, monkeypatch, day):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    return card


def _approve(eng, owner, card):
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _state(eng, number):
    with eng.connect() as conn:
        row = conn.execute(select(t.invoice.c.outstanding, t.invoice.c.status).where(
            t.invoice.c.number == number)).one()
    return row.outstanding, row.status


def _export(eng, owner, monkeypatch):
    """The invoices and payments areas of the export of 1 to 15 Nov 2026, each file as its rows under its
    header, and the counts the reply gives."""
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    read = door.act(eng, "export_books", {"areas": ["invoices", "payments"], **PERIOD}, owner)
    assert read["kind"] == "read", read
    with zipfile.ZipFile(db.data_root() / "exports" / read["data"]["path"]) as zf:
        files = {name: list(csv.reader(io.StringIO(zf.read(name).decode("utf-8"))))
                 for name in ("invoices.csv", "payments.csv", "allocations.csv")}
    assert files["allocations.csv"][0] == ["payment", "invoice", "currency", "amount"]
    counts = {f["name"]: f["rows"] for f in read["data"]["files"]}
    return {name: rows[1:] for name, rows in files.items()}, counts


def _payments(files):
    return [(row[0], row[4], row[8]) for row in files["payments.csv"]]


def _invoice_row(files, number):
    (row,) = [row for row in files["invoices.csv"] if row[0] == number]
    return row[6], row[7]


def test_an_undone_payment_leaves_the_allocations_file_and_the_next_payment_is_listed_alone(engine, monkeypatch):
    """Pay an invoice: the allocations file lists the payment. Undo the payment: the file lists nothing, while the
    payments file still lists the payment as cancelled and the invoice owes 500.00 again. Pay again: the card
    applies the full 500.00, and the file lists the new payment only."""
    eng, owner = engine, door.person(engine)
    invoice = _approve(eng, owner, _card(eng, owner, "create_invoice", {
        "customer": CUSTOMER, "items": [{"item": "Motor Housing Unit", "quantity": "5", "rate": "100.00"}]},
        monkeypatch, "2026-11-02"))["data"]["number"]
    first = _approve(eng, owner, _card(eng, owner, "record_payment", {
        "customer": CUSTOMER, "amount": "500.00", "invoice": invoice}, monkeypatch, "2026-11-05"))["data"]["number"]
    assert _state(eng, invoice) == (Decimal("0.00"), "paid")

    files, counts = _export(eng, owner, monkeypatch)
    assert files["allocations.csv"] == [[first, invoice, "USD", "500.00"]]
    assert counts["allocations.csv"] == 1
    assert _payments(files) == [(first, "500.00", "submitted")]
    assert _invoice_row(files, invoice) == ("0.00", "paid")

    # the payment undone: its card says the invoice owes its 500.00 again
    undo = _card(eng, owner, "reverse_payment", {"payment": first}, monkeypatch, "2026-11-08")
    owes = next(row for row in undo["rows"] if row["label"] == "Owes again")
    assert owes["value"] == f"{invoice} (500.00 of 500.00 outstanding)", undo["rows"]
    _approve(eng, owner, undo)
    assert _state(eng, invoice) == (Decimal("500.00"), "submitted")

    files, counts = _export(eng, owner, monkeypatch)
    assert files["allocations.csv"] == []
    assert counts["allocations.csv"] == 0
    assert _payments(files) == [(first, "500.00", "cancelled")]
    assert _invoice_row(files, invoice) == ("500.00", "submitted")

    # paid again: the card applies the full 500.00, the undone payment's share no longer counts
    again = _card(eng, owner, "record_payment", {"customer": CUSTOMER, "amount": "500.00", "invoice": invoice},
                  monkeypatch, "2026-11-10")
    applied = next(row for row in again["rows"] if row["label"] == "Applied to")
    assert applied["value"] == f"{invoice} (500.00 of 500.00 outstanding), now paid", again["rows"]
    second = _approve(eng, owner, again)["data"]["number"]
    assert second != first
    assert _state(eng, invoice) == (Decimal("0.00"), "paid")

    files, counts = _export(eng, owner, monkeypatch)
    assert files["allocations.csv"] == [[second, invoice, "USD", "500.00"]]
    assert counts["allocations.csv"] == 1
    assert _payments(files) == [(first, "500.00", "cancelled"), (second, "500.00", "submitted")]
    assert _invoice_row(files, invoice) == ("0.00", "paid")
