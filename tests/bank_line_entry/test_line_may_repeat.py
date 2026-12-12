"""Posting a line that may repeat another stored line warns first.

The card's first warning names the stored line the line may repeat, so the
owner posts only a separate bank line. A line with no like line warns of
nothing.
"""
from __future__ import annotations

import pytest
from conftest import drop_everything, empty_books
from service_doubles import plant_services

from erpclaw_core import db, door, setup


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


def approve(engine, owner, card):
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _import(engine, owner, name, content):
    return approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1100", "file_name": name, "content": content}, owner))


def test_posting_a_line_that_may_repeat_warns_first(books):
    engine, owner = books
    _import(engine, owner, "a.csv",
            "date,amount,description,reference\n2026-11-03,-9.50,Card fee,FEE-A\n")
    _import(engine, owner, "b.csv",
            "date,amount,description,reference\n2026-11-04,-9.50,Card fee,FEE-B\n")
    card = door.act(engine, "post_line_entry", {
        "account": "1100", "statement": "b.csv", "line_no": 1,
        "entry_kind": "expense", "to_account": "6300"}, owner)
    assert card["kind"] == "card", card
    assert card["warnings"][0] == (
        "Line 1 of b.csv may repeat a.csv line 1. "
        "Post it only if it is a separate bank line.")
    card = door.act(engine, "post_line_entry", {
        "account": "1100", "statement": "a.csv", "line_no": 1,
        "entry_kind": "expense", "to_account": "6300"}, owner)
    assert card["kind"] == "card", card
    assert card["warnings"][0] == (
        "Line 1 of a.csv may repeat b.csv line 1. "
        "Post it only if it is a separate bank line.")


def test_posting_a_line_with_no_like_line_warns_of_nothing(books):
    engine, owner = books
    _import(engine, owner, "a.csv",
            "date,amount,description,reference\n2026-11-03,-9.50,Card fee,FEE-A\n")
    _import(engine, owner, "c.csv",
            "date,amount,description,reference\n2026-11-05,-45.50,Office supplies,SEED-9\n")
    card = door.act(engine, "post_line_entry", {
        "account": "1100", "statement": "c.csv", "line_no": 1,
        "entry_kind": "expense", "to_account": "6300"}, owner)
    assert card["kind"] == "card", card
    assert card["warnings"] == []
    posted = approve(engine, owner, card)
    assert posted["data"] == {"number": "JE-2026-00001"}
