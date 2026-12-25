"""An expense from a bank line, through the door on fresh books."""
from __future__ import annotations

from datetime import date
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


CSV = "date,amount,description,reference\n2026-11-05,-45.50,Office supplies,SEED-9\n"


def _line(engine, statement_id, line_no=1):
    with engine.connect() as conn:
        return dict(conn.execute(select(t.statement_line).where(
            t.statement_line.c.statement_id == statement_id,
            t.statement_line.c.line_no == line_no)).mappings().one())


def _statement(engine, name):
    with engine.connect() as conn:
        return dict(conn.execute(select(t.statement).where(
            t.statement.c.name == name)).mappings().one())


def _links(engine):
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(select(t.link)).mappings()]


def _posting_lines(engine, voucher_type, voucher_id):
    le, p, a, party = m.ledger_entry, m.posting, m.account, m.party
    with engine.connect() as conn:
        posting = dict(conn.execute(select(p).where(
            p.c.voucher_type == voucher_type, p.c.voucher_id == voucher_id)).mappings().one())
        rows = conn.execute(select(
            le.c.line_no, a.c.number, a.c.name, party.c.name.label("party"),
            le.c.functional_debit, le.c.functional_credit).join(
            a, a.c.id == le.c.account_id).outerjoin(
            party, party.c.id == le.c.party_id).where(
            le.c.posting_id == posting["id"]).order_by(le.c.line_no)).mappings().all()
        return posting, [dict(r) for r in rows]


def test_expense_posts_and_matches(books):
    engine, owner = books
    approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1100", "file_name": "november.csv", "content": CSV}, owner))
    card = door.act(engine, "post_line_entry", {
        "account": "1100", "statement": "november.csv", "line_no": 1,
        "entry_kind": "expense", "to_account": "6300"}, owner)
    assert card["kind"] == "card", card
    figures = rows_by_label(card)
    assert figures["Line amount"] == ["-45.50"]
    assert figures["Posted"] == ["45.50"]
    assert [b["amount"] for b in card["books"]] == ["45.50", "45.50"]
    posted = approve(engine, owner, card)
    assert posted["data"] == {"number": "JE-2026-00001"}
    _, lines = _posting_lines(engine, "journal", "JE-2026-00001")
    assert [(r["number"], r["functional_debit"], r["functional_credit"]) for r in lines] == [
        ("6300", Decimal("45.50"), Decimal("0.00")),
        ("1100", Decimal("0.00"), Decimal("45.50"))]
    statement = _statement(engine, "november.csv")
    assert _line(engine, statement["id"])["status"] == "matched"
    links = _links(engine)
    assert len(links) == 1
    assert links[0]["statement_line_id"] == _line(engine, statement["id"])["id"]
    assert links[0]["allocated_amount"] == Decimal("-45.50")
    assert links[0]["clearance_date"] == date(2026, 11, 5)


def test_matched_line_refuses(books):
    engine, owner = books
    approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1100", "file_name": "november.csv", "content": CSV}, owner))
    approve(engine, owner, door.act(engine, "post_line_entry", {
        "account": "1100", "statement": "november.csv", "line_no": 1,
        "entry_kind": "expense", "to_account": "6300"}, owner))
    refused = door.act(engine, "post_line_entry", {
        "account": "1100", "statement": "november.csv", "line_no": 1,
        "entry_kind": "expense", "to_account": "6300"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "line_already_matched"), refused
    assert refused["text"] == "Line 1 of november.csv is matched already."


def test_unknown_line_refuses(books):
    engine, owner = books
    approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1100", "file_name": "november.csv", "content": CSV}, owner))
    refused = door.act(engine, "post_line_entry", {
        "account": "1100", "statement": "november.csv", "line_no": 4,
        "entry_kind": "expense", "to_account": "6300"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "statement_line_unknown"), refused
    assert refused["text"] == "Line 4 is not on november.csv."


def test_unknown_statement_refuses(books):
    engine, owner = books
    approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1100", "file_name": "november.csv", "content": CSV}, owner))
    refused = door.act(engine, "post_line_entry", {
        "account": "1100", "statement": "october.csv", "line_no": 1,
        "entry_kind": "expense", "to_account": "6300"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "statement_unknown"), refused


def test_deposit_with_expense_refuses(books):
    engine, owner = books
    approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1100", "file_name": "november.csv",
        "content": "date,amount,description,reference\n2026-11-05,45.50,Refund,SEED-9\n"}, owner))
    refused = door.act(engine, "post_line_entry", {
        "account": "1100", "statement": "november.csv", "line_no": 1,
        "entry_kind": "expense", "to_account": "6300"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "line_direction"), refused
    assert refused["text"] == ("Line 1 of november.csv is a deposit of 45.50; an expense "
                               "comes from a withdrawal. Enter a supplier's refund or an "
                               "expense refund by hand.")


def test_control_account_refuses(books):
    engine, owner = books
    approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1100", "file_name": "november.csv", "content": CSV}, owner))
    refused = door.act(engine, "post_line_entry", {
        "account": "1100", "statement": "november.csv", "line_no": 1,
        "entry_kind": "expense", "to_account": "1200"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "control_account"), refused
    assert "holds what customers owe" in refused["text"]
    refused = door.act(engine, "post_line_entry", {
        "account": "1100", "statement": "november.csv", "line_no": 1,
        "entry_kind": "expense", "to_account": "2100"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "control_account"), refused
    assert "holds what is owed to suppliers" in refused["text"]


def test_bank_account_as_expense_refuses(books):
    engine, owner = books
    approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1100", "file_name": "november.csv", "content": CSV}, owner))
    approve(engine, owner, door.act(engine, "add_bank_account", {
        "name": "Savings 4421", "bank": "First Bank", "account_no": "4421"}, owner))
    refused = door.act(engine, "post_line_entry", {
        "account": "1100", "statement": "november.csv", "line_no": 1,
        "entry_kind": "expense", "to_account": "1110"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "account_is_bank"), refused
    assert "use the transfer kind" in refused["text"]


def test_missing_kind_refuses(books):
    engine, owner = books
    approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1100", "file_name": "november.csv", "content": CSV}, owner))
    refused = door.act(engine, "post_line_entry", {
        "account": "1100", "statement": "november.csv", "line_no": 1}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "entry_kind_needed"), refused
    assert refused["text"] == "Say which entry this line makes: an expense, a transfer or a payment."


def test_account_read_from_words_has_the_note_on_the_card(books):
    engine, owner = books
    approve(engine, owner, door.act(engine, "add_bank_account", {
        "name": "Savings 4421", "bank": "First Bank", "account_no": "4421"}, owner))
    approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1110", "file_name": "november.csv", "content": CSV}, owner))
    card = door.act(engine, "post_line_entry", {
        "account": "savings", "statement": "november.csv", "line_no": 1,
        "entry_kind": "expense", "to_account": "6300"}, owner)
    assert card["kind"] == "card", card
    assert [(p["field"], p["value"], p["text"]) for p in card.get("filled_in", []) if p["why"] == "read_as"] == [
        ("account", "1110 Savings 4421", "'savings' was read as 1110 Savings 4421.")]
