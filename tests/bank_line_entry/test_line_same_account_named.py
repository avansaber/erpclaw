"""A transfer from a bank line to the statement's own account is refused, and the refusal names that account."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from erpclaw_bank import tables as t
from erpclaw_core import db, door, setup

from conftest import drop_everything, empty_books
from service_doubles import plant_services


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


def _approve(engine, owner, card):
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted


def _import(engine, owner, amount):
    _approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1100", "file_name": "november.csv",
        "content": f"date,amount,description,reference\n2026-11-05,{amount},Transfer,MOVE-1\n"}, owner))


@pytest.mark.parametrize("amount", ["-500.00", "200.00"])
@pytest.mark.parametrize("said", ["1100", "Bank"])
def test_same_account_refusal_names_the_account(books, amount, said):
    engine, owner = books
    _import(engine, owner, amount)
    refused = door.act(engine, "post_line_entry", {
        "account": "1100", "statement": "november.csv", "line_no": 1,
        "entry_kind": "transfer", "to_account": said}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "same_account"
    assert refused["field"] == "to_account"
    assert refused["text"] == ("1100 Bank is the statement's own account; the money already sits there. "
                               "Name the other bank account this line moves to.")


def test_refusal_leaves_the_line_unmatched(books):
    engine, owner = books
    _import(engine, owner, "-500.00")
    refused = door.act(engine, "post_line_entry", {
        "account": "1100", "statement": "november.csv", "line_no": 1,
        "entry_kind": "transfer", "to_account": "1100"}, owner)
    assert refused["code"] == "same_account"
    with engine.connect() as conn:
        assert conn.execute(select(t.statement_line.c.status)).scalars().all() == ["unmatched"]
        assert conn.execute(select(t.link)).first() is None


def test_another_bank_account_still_posts(books):
    engine, owner = books
    _approve(engine, owner, door.act(engine, "add_bank_account", {
        "name": "Savings 4421", "bank": "First Bank", "account_no": "4421"}, owner))
    _import(engine, owner, "-500.00")
    card = door.act(engine, "post_line_entry", {
        "account": "1100", "statement": "november.csv", "line_no": 1,
        "entry_kind": "transfer", "to_account": "1110"}, owner)
    assert card["kind"] == "card", card
