"""A customer receipt from a bank line, through the door on fresh books."""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from erpclaw_bank import tables as t
from erpclaw_core import door
from erpclaw_core import models as m

import pytest
from conftest import drop_everything, empty_books
from service_doubles import plant_services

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
    plant_services(monkeypatch)
    eng = empty_books()
    try:
        setup.create_company(eng, "Test Co")
        db.mark_demo(eng)
        owner = door.person(eng)
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _setup_customer_with_invoice(engine, owner):
    approve(engine, owner, door.act(engine, "add_customer", {"name": "Wayne Enterprises"}, owner))
    approve(engine, owner, door.act(engine, "add_item", {
        "name": "Circuit Board", "price": "45.00", "unit": "each", "kind": "service"}, owner))
    card = door.act(engine, "create_invoice", {
        "customer": "Wayne Enterprises",
        "items": [{"item": "Circuit Board", "quantity": "2", "rate": "45.00"}]}, owner)
    posted = approve(engine, owner, card)
    return posted["data"]["number"]


def _posting_lines(engine, voucher_type, voucher_id):
    le, p, a, party = m.ledger_entry, m.posting, m.account, m.party
    with engine.connect() as conn:
        posting = dict(conn.execute(select(p).where(
            p.c.voucher_type == voucher_type, p.c.voucher_id == voucher_id)).mappings().one())
        rows = conn.execute(select(
            a.c.number, a.c.name, party.c.name.label("party"),
            le.c.functional_debit, le.c.functional_credit).join(
            a, a.c.id == le.c.account_id).outerjoin(
            party, party.c.id == le.c.party_id).where(
            le.c.posting_id == posting["id"]).order_by(le.c.line_no)).mappings().all()
        return [dict(r) for r in rows]


def test_receipt_pays_oldest_first(books, monkeypatch):
    engine, owner = books
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-03")
    number = _setup_customer_with_invoice(engine, owner)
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
    assert figures["Amount received"] == ["90.00"]
    assert figures["Applied to"] == ["90.00", "90.00"]
    assert [b["amount"] for b in card["books"]] == ["90.00", "90.00"]
    posted = approve(engine, owner, card)
    pay_number = posted["data"]["number"]
    assert pay_number.startswith("PAY-2026-")
    with engine.connect() as conn:
        pay_table = m.metadata.tables.get("sales_payment")
        pay = dict(conn.execute(select(pay_table).where(
            pay_table.c.number == pay_number)).mappings().one())
    lines = _posting_lines(engine, "sales_payment", pay["id"])
    assert [(r["number"], r["functional_debit"], r["functional_credit"], r["party"]) for r in lines] == [
        ("1100", Decimal("90.00"), Decimal("0.00"), None),
        ("1200", Decimal("0.00"), Decimal("90.00"), "Wayne Enterprises")]
    with engine.connect() as conn:
        inv_table = m.metadata.tables.get("sales_invoice")
        inv = dict(conn.execute(select(inv_table).where(
            inv_table.c.number == number)).mappings().one())
        assert (inv["status"], inv["outstanding"]) == ("paid", Decimal("0.00"))
        statement = dict(conn.execute(select(t.statement).where(
            t.statement.c.name == "november.csv")).mappings().one())
        line = dict(conn.execute(select(t.statement_line).where(
            t.statement_line.c.statement_id == statement["id"],
            t.statement_line.c.line_no == 1)).mappings().one())
        assert line["status"] == "matched"


def test_unknown_party_refuses(books):
    engine, owner = books
    _setup_customer_with_invoice(engine, owner)
    approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1100", "file_name": "november.csv",
        "content": "date,amount,description,reference\n2026-11-14,90.00,Wayne payment,WAY-9\n"},
        owner))
    refused = door.act(engine, "post_line_entry", {
        "account": "1100", "statement": "november.csv", "line_no": 1,
        "entry_kind": "payment", "party": "Nobody At All"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "party_unknown"), refused


def test_supplier_name_for_receipt_refuses(books):
    engine, owner = books
    _setup_customer_with_invoice(engine, owner)
    approve(engine, owner, door.act(engine, "add_supplier", {"name": "Elm Bearing Foundry"}, owner))
    approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1100", "file_name": "november.csv",
        "content": "date,amount,description,reference\n2026-11-14,90.00,Wayne payment,WAY-9\n"},
        owner))
    refused = door.act(engine, "post_line_entry", {
        "account": "1100", "statement": "november.csv", "line_no": 1,
        "entry_kind": "payment", "party": "Elm Bearing Foundry"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "party_unknown"), refused
