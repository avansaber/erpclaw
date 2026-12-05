"""A supplier payment from a bank line, through the door on fresh books."""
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


def _setup_supplier_owed(engine, owner, amount="300.00"):
    approve(engine, owner, door.act(engine, "add_supplier", {"name": "Elm Bearing Foundry"}, owner))
    approve(engine, owner, door.act(engine, "record_opening_position", {
        "supplier_lines": [{"supplier": "Elm Bearing Foundry", "amount": amount}]}, owner))


def _posting_lines(engine, voucher_type, voucher_id):
    le, p, a, party = m.ledger_entry, m.posting, m.account, m.party
    with engine.connect() as conn:
        posting = dict(conn.execute(select(p).where(
            p.c.voucher_type == voucher_type, p.c.voucher_id == voucher_id)).mappings().one())
        rows = conn.execute(select(
            a.c.number, party.c.name.label("party"),
            le.c.functional_debit, le.c.functional_credit).join(
            a, a.c.id == le.c.account_id).outerjoin(
            party, party.c.id == le.c.party_id).where(
            le.c.posting_id == posting["id"]).order_by(le.c.line_no)).mappings().all()
        return [dict(r) for r in rows]


def test_supplier_payment_posts_and_matches(books):
    engine, owner = books
    _setup_supplier_owed(engine, owner)
    approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1100", "file_name": "november.csv",
        "content": "date,amount,description,reference\n2026-11-14,-300.00,Elm payment,ELM-2\n"},
        owner))
    card = door.act(engine, "post_line_entry", {
        "account": "1100", "statement": "november.csv", "line_no": 1,
        "entry_kind": "payment", "party": "Elm Bearing Foundry"}, owner)
    assert card["kind"] == "card", card
    figures = rows_by_label(card)
    assert figures["Amount"] == ["300.00"]
    assert figures["Total still owed"] == ["0.00"]
    assert [b["amount"] for b in card["books"]] == ["300.00", "300.00"]
    posted = approve(engine, owner, card)
    pay_number = posted["data"]["number"]
    assert pay_number.startswith("SPAY-2026-")
    with engine.connect() as conn:
        pay_table = m.metadata.tables.get("supplier_payment")
        pay = dict(conn.execute(select(pay_table).where(
            pay_table.c.number == pay_number)).mappings().one())
    lines = _posting_lines(engine, "supplier_payment", pay["id"])
    assert [(r["number"], r["functional_debit"], r["functional_credit"], r["party"]) for r in lines] == [
        ("2100", Decimal("300.00"), Decimal("0.00"), "Elm Bearing Foundry"),
        ("1100", Decimal("0.00"), Decimal("300.00"), None)]
    with engine.connect() as conn:
        statement = dict(conn.execute(select(t.statement).where(
            t.statement.c.name == "november.csv")).mappings().one())
        line = dict(conn.execute(select(t.statement_line).where(
            t.statement_line.c.statement_id == statement["id"],
            t.statement_line.c.line_no == 1)).mappings().one())
        assert line["status"] == "matched"


def test_payment_above_owed_refuses(books):
    engine, owner = books
    _setup_supplier_owed(engine, owner, "100.00")
    approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1100", "file_name": "november.csv",
        "content": "date,amount,description,reference\n2026-11-14,-300.00,Elm payment,ELM-2\n"},
        owner))
    refused = door.act(engine, "post_line_entry", {
        "account": "1100", "statement": "november.csv", "line_no": 1,
        "entry_kind": "payment", "party": "Elm Bearing Foundry"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "payment_above_owed"), refused


def test_customer_name_for_supplier_payment_refuses(books):
    engine, owner = books
    _setup_supplier_owed(engine, owner)
    approve(engine, owner, door.act(engine, "add_customer", {"name": "Wayne Enterprises"}, owner))
    approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1100", "file_name": "november.csv",
        "content": "date,amount,description,reference\n2026-11-14,-300.00,Elm payment,ELM-2\n"},
        owner))
    refused = door.act(engine, "post_line_entry", {
        "account": "1100", "statement": "november.csv", "line_no": 1,
        "entry_kind": "payment", "party": "Wayne Enterprises"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "party_unknown"), refused
