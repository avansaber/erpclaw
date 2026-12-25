"""A rule proposal fills the card, and the line stays matched afterwards."""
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


CSV = "date,amount,description,reference\n2026-11-07,-12.00,Monthly fee,FEE-NOV\n"


def test_proposal_fills_card(books, monkeypatch):
    engine, owner = books
    approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1100", "file_name": "november.csv", "content": CSV}, owner))
    with engine.connect() as conn:
        acc = dict(conn.execute(select(m.account).where(
            m.account.c.number == "6300")).mappings().one())

    def _propose(ctx, line):
        return {"rule": "Monthly fee", "entry_kind": "expense",
                "account_id": acc["id"], "party_id": None, "memo": None}

    import erpclaw_bank.rule_match as rule_match

    monkeypatch.setattr(rule_match, "propose", _propose)
    card = door.act(engine, "post_line_entry", {
        "account": "1100", "statement": "november.csv", "line_no": 1}, owner)
    assert card["kind"] == "card", card
    filled = [(e["field"], e["value"]) for e in card["filled_in"]]
    assert ("entry_kind", "expense") in filled
    assert ("to_account", "6300 Office Supplies") in filled
    assert ("rule", "Monthly fee") in filled
    posted = approve(engine, owner, card)
    assert posted["data"] == {"number": "JE-2026-00001"}


def test_second_approval_returns_stored_outcome(books):
    engine, owner = books
    approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1100", "file_name": "november.csv", "content": CSV}, owner))
    card = door.act(engine, "post_line_entry", {
        "account": "1100", "statement": "november.csv", "line_no": 1,
        "entry_kind": "expense", "to_account": "6300"}, owner)
    first = approve(engine, owner, card)
    again = door.approve(engine, card["card_id"], card["digest"], owner)
    assert again["kind"] == "posted", again
    assert again["data"] == first["data"]
    with engine.connect() as conn:
        count = len(conn.execute(select(m.posting.c.id).where(
            m.posting.c.voucher_type == "journal")).all())
        assert count == 1
        links = list(conn.execute(select(t.link)).mappings())
        assert len(links) == 1


def test_reconcile_counts_line_as_matched(books, monkeypatch):
    engine, owner = books
    approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1100", "file_name": "november.csv", "content": CSV}, owner))
    approve(engine, owner, door.act(engine, "post_line_entry", {
        "account": "1100", "statement": "november.csv", "line_no": 1,
        "entry_kind": "expense", "to_account": "6300"}, owner))
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-30")
    card = door.act(engine, "reconcile_account", {
        "account": "1100", "statement": "november.csv",
        "statement_date": "2026-11-30", "closing_balance": "-12.00"}, owner)
    assert card["kind"] == "card", card
    rows = {row["label"]: row["value"] for row in card["rows"]}
    assert rows["Difference"] == "0.00", card
    # the pair of the entry is a person's pair: it stays as it is, so the card neither makes it again nor asks
    assert "Pair" not in rows and "Open line" not in rows, card
    approve(engine, owner, card)
    with engine.connect() as conn:
        links = list(conn.execute(select(t.link)).mappings())
    assert [(x["pair_kind"], Decimal(x["allocated_amount"])) for x in links] == [("entry", Decimal("-12.00"))]


def test_reconciled_statement_refuses(books, monkeypatch):
    engine, owner = books
    approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1100", "file_name": "november.csv",
        "content": ("date,amount,description,reference\n"
                    "2026-11-07,-12.00,Monthly fee,FEE-NOV\n"
                    "2026-11-10,-5.00,Extra,EX-1\n")}, owner))
    approve(engine, owner, door.act(engine, "post_line_entry", {
        "account": "1100", "statement": "november.csv", "line_no": 1,
        "entry_kind": "expense", "to_account": "6300"}, owner))
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-30")
    # closed on 8 Nov: line 2 of 10 Nov is after the day, so it does not stop the closing
    approve(engine, owner, door.act(engine, "reconcile_account", {
        "account": "1100", "statement": "november.csv",
        "statement_date": "2026-11-08", "closing_balance": "-12.00"}, owner))
    with engine.connect() as conn:
        statement = dict(conn.execute(select(t.statement).where(
            t.statement.c.name == "november.csv")).mappings().one())
        assert statement["status"] == "reconciled"
    refused = door.act(engine, "post_line_entry", {
        "account": "1100", "statement": "november.csv", "line_no": 1,
        "entry_kind": "expense", "to_account": "6300"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "line_counted"), refused
    assert refused["text"] == ("A closing of 8 Nov 2026 counts line 1 of november.csv. "
                               "Open it again first with reopen_statement, then make the entry.")
