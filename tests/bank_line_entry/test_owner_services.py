"""The card against the services that own each entry, through the door on fresh books.

No doubles: the expense posts through the journal service, the transfer
through the transfer service, the receipt through the customer payment
service and the supplier payment through the core's, and each line ends
matched to the entry it made.
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from erpclaw_bank import tables as t
from erpclaw_core import door
from erpclaw_core import models as m

import pytest
from conftest import drop_everything, empty_books

from erpclaw_core import db, setup


def approve(engine, owner, card):
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def rows_by_label(card):
    out = {}
    for row in card["rows"]:
        out.setdefault(row["label"], []).extend(row["amounts"])
    return out


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    eng = empty_books()
    try:
        setup.create_company(eng, "Test Co")
        db.mark_demo(eng)
        owner = door.person(eng)
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def test_real_expense(books):
    engine, owner = books
    approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1100", "file_name": "november.csv",
        "content": "date,amount,description,reference\n2026-11-05,-45.50,Office supplies,SEED-9\n"},
        owner))
    card = door.act(engine, "post_line_entry", {
        "account": "1100", "statement": "november.csv", "line_no": 1,
        "entry_kind": "expense", "to_account": "6300"}, owner)
    assert card["kind"] == "card", card
    figures = rows_by_label(card)
    assert figures["Line amount"] == ["-45.50"]
    assert figures["Posted"] == ["45.50"]
    posted = approve(engine, owner, card)
    assert posted["data"] == {"number": "JE-2026-00001"}, posted
    with engine.connect() as conn:
        line = dict(conn.execute(select(t.statement_line).where(
            t.statement_line.c.line_no == 1)).mappings().one())
        assert line["status"] == "matched"


def test_real_transfer(books):
    engine, owner = books
    approve(engine, owner, door.act(engine, "add_bank_account", {
        "name": "Savings 4421", "bank": "First Bank", "account_no": "4421"}, owner))
    approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1100", "file_name": "november.csv",
        "content": "date,amount,description,reference\n2026-11-05,-500.00,Transfer to savings,MOVE-1\n"},
        owner))
    posted = approve(engine, owner, door.act(engine, "post_line_entry", {
        "account": "1100", "statement": "november.csv", "line_no": 1,
        "entry_kind": "transfer", "to_account": "1110"}, owner))
    assert posted["data"] == {"number": "TR-2026-00001"}, posted


def test_real_receipt(books, monkeypatch):
    engine, owner = books
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-03")
    approve(engine, owner, door.act(engine, "add_customer", {"name": "Wayne Enterprises"}, owner))
    approve(engine, owner, door.act(engine, "add_item", {
        "name": "Circuit Board", "price": "45.00", "unit": "each", "kind": "service"}, owner))
    approve(engine, owner, door.act(engine, "create_invoice", {
        "customer": "Wayne Enterprises",
        "items": [{"item": "Circuit Board", "quantity": "2", "rate": "45.00"}]}, owner))
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1100", "file_name": "november.csv",
        "content": "date,amount,description,reference\n2026-11-14,90.00,Wayne payment,WAY-9\n"},
        owner))
    card = door.act(engine, "post_line_entry", {
        "account": "1100", "statement": "november.csv", "line_no": 1,
        "entry_kind": "payment", "party": "Wayne Enterprises"}, owner)
    assert card["kind"] == "card", card
    figures = rows_by_label(card)
    assert figures["Amount received"] == ["90.00"], figures
    assert figures["Applied to"] == ["90.00", "90.00"], figures
    assert [b["amount"] for b in card["books"]] == ["90.00", "90.00"]
    posted = approve(engine, owner, card)
    assert posted["data"]["number"].startswith("PAY-2026-"), posted


def test_the_answer_of_a_customer_line_names_the_invoice_and_what_stands_ahead(books, monkeypatch):
    engine, owner = books
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-03")
    approve(engine, owner, door.act(engine, "add_customer", {"name": "Wayne Enterprises"}, owner))
    approve(engine, owner, door.act(engine, "add_item", {
        "name": "Circuit Board", "price": "45.00", "unit": "each", "kind": "service"}, owner))
    invoice = approve(engine, owner, door.act(engine, "create_invoice", {
        "customer": "Wayne Enterprises",
        "items": [{"item": "Circuit Board", "quantity": "2", "rate": "45.00"}]}, owner))
    number = invoice["data"]["number"]
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1100", "file_name": "november.csv",
        "content": "date,amount,description,reference\n2026-11-14,100.00,Wayne payment,WAY-9\n"}, owner))
    card = door.act(engine, "post_line_entry", {
        "account": "1100", "statement": "november.csv", "line_no": 1,
        "entry_kind": "payment", "party": "Wayne Enterprises"}, owner)
    posted = approve(engine, owner, card)
    assert f" It paid {number} 90.00." in posted["text"], posted["text"]
    assert " 10.00 USD was not matched to an invoice and stands as money ahead." in posted["text"], posted["text"]
    whats = [(a["what"], a["of"], a["value"]) for a in posted["amounts"]]
    assert whats == [("amount", "PAY-2026-00001", "100.00"), ("applied", number, "90.00"),
                     ("owed_after", "Wayne Enterprises", "10.00")], posted["amounts"]


def test_real_supplier(books):
    engine, owner = books
    approve(engine, owner, door.act(engine, "add_supplier", {"name": "Elm Bearing Foundry"}, owner))
    approve(engine, owner, door.act(engine, "record_opening_position", {
        "supplier_lines": [{"supplier": "Elm Bearing Foundry", "amount": "300.00"}]}, owner))
    approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1100", "file_name": "november.csv",
        "content": "date,amount,description,reference\n2026-11-14,-300.00,Elm payment,ELM-2\n"},
        owner))
    card = door.act(engine, "post_line_entry", {
        "account": "1100", "statement": "november.csv", "line_no": 1,
        "entry_kind": "payment", "party": "Elm Bearing Foundry"}, owner)
    assert card["kind"] == "card", card
    figures = rows_by_label(card)
    assert figures["Amount"] == ["300.00"], figures
    assert figures["Total still owed"] == ["0.00"], figures
    posted = approve(engine, owner, card)
    assert posted["data"]["number"].startswith("SPAY-2026-"), posted


def test_the_answer_of_a_supplier_line_names_what_was_paid_and_what_is_still_owed(books):
    engine, owner = books
    approve(engine, owner, door.act(engine, "add_supplier", {"name": "Elm Bearing Foundry"}, owner))
    approve(engine, owner, door.act(engine, "record_opening_position", {
        "supplier_lines": [{"supplier": "Elm Bearing Foundry", "amount": "300.00"}]}, owner))
    approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1100", "file_name": "november.csv",
        "content": "date,amount,description,reference\n2026-11-14,-100.00,Elm payment,ELM-2\n"}, owner))
    card = door.act(engine, "post_line_entry", {
        "account": "1100", "statement": "november.csv", "line_no": 1,
        "entry_kind": "payment", "party": "Elm Bearing Foundry"}, owner)
    posted = approve(engine, owner, card)
    assert " It paid " in posted["text"] and " 100.00." in posted["text"], posted["text"]
    assert "Still owed to Elm Bearing Foundry: 200.00 USD." in posted["text"], posted["text"]
    assert [a["what"] for a in posted["amounts"]] == ["amount", "applied", "owed_after"], posted["amounts"]
