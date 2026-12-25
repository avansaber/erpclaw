"""A bank rule names its customer or supplier by the words of the name, in both kinds. A name that holds the
words in one kind wins, even beside a similar name in the other; a part that is in both kinds is a question."""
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


def _rule(engine, owner, party):
    return door.act(engine, "add_bank_rule", {"name": "Receipts", "entry_kind": "payment", "party": party}, owner)


def test_a_part_that_is_in_a_customer_and_a_supplier_is_a_question(books):
    engine, owner = books
    approve(engine, owner, door.act(engine, "add_customer", {"name": "Smith & Sons"}, owner))
    approve(engine, owner, door.act(engine, "add_supplier", {"name": "Smith Supplies"}, owner))
    out = _rule(engine, owner, "Smith")
    assert (out["kind"], out["code"]) == ("refusal", "party_ambiguous"), out
    assert sorted(c["label"] for c in out["choices"]) == ["Smith & Sons", "Smith Supplies"]


def test_a_supplier_word_for_word_beats_a_similar_customer(books):
    engine, owner = books
    approve(engine, owner, door.act(engine, "add_customer", {"name": "Smyth Supplies"}, owner))
    approve(engine, owner, door.act(engine, "add_supplier", {"name": "Smith Supplies Ltd"}, owner))
    card = _rule(engine, owner, "Smith Supplies")
    assert card["kind"] == "card", card
    assert ["Party", "Smith Supplies Ltd"] in [[r["label"], r["value"]] for r in card["rows"]]
    assert "Smyth" not in str(card["rows"])


def test_only_a_similar_name_is_the_core_question(books):
    engine, owner = books
    approve(engine, owner, door.act(engine, "add_customer", {"name": "Harris Joinery"}, owner))
    out = _rule(engine, owner, "Morris Joinery")
    assert (out["kind"], out["code"]) == ("refusal", "party_ambiguous"), out
    assert out["text"] == (
        "There is no customer or supplier called Morris Joinery. A similar name is in the books: Harris Joinery. "
        "Ask the person which one. Do not choose for them. If it is a new one, add Morris Joinery first.")
    assert [c["label"] for c in out["choices"]] == ["Harris Joinery"]
