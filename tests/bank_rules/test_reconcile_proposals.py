"""The reconcile card shows each matched line's proposed entry, else stays as today."""
from __future__ import annotations

import pytest
from conftest import drop_everything, empty_books

from erpclaw_core import db, door, setup


def approve(engine, owner, card):
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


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


CSV = "date,amount,description,reference\n2026-11-07,-12.00,Monthly fee,FEE-NOV\n"


def _reconcile(engine, owner):
    return door.act(engine, "reconcile_account", {
        "account": "1100", "statement": "november.csv",
        "statement_date": "2026-11-15", "closing_balance": "-12.00"}, owner)


def test_without_rule_card_holds_no_proposal(books):
    engine, owner = books
    approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1100", "file_name": "november.csv", "content": CSV}, owner))
    card = _reconcile(engine, owner)
    assert card["kind"] == "card", card
    assert not [row for row in card["rows"] if row["label"].startswith("Rule ")]
    assert [row for row in card["rows"] if row["label"] == "Unmatched"]


def test_with_rule_card_proposes(books):
    engine, owner = books
    approve(engine, owner, door.act(engine, "add_bank_rule", {
        "name": "Monthly fee", "text": "Monthly fee",
        "entry_kind": "expense", "account": "6300"}, owner))
    approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1100", "file_name": "november.csv", "content": CSV}, owner))
    card = _reconcile(engine, owner)
    assert card["kind"] == "card", card
    proposals = [row for row in card["rows"] if row["label"] == "Rule Monthly fee proposes"]
    assert len(proposals) == 1
    assert proposals[0]["value"] == "line 1: expense to 6300 Office Supplies"
