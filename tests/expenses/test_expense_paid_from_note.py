"""A paying account read by word shows its note on the expense card."""
from __future__ import annotations

import sys

sys.path.insert(0, "tests")

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m

TODAY = "2026-11-17"


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Expense Note Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        posted = door.approve(eng, card["card_id"], card["digest"], owner)
        assert posted["kind"] == "posted", posted
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _approve(eng, owner, card):
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _add_cash(eng, owner):
    return _approve(eng, owner, door.act(eng, "add_cash_account", {}, owner))


def _add_bank(eng, owner, name, account_no=None):
    fields = {"name": name}
    if account_no is not None:
        fields["account_no"] = account_no
    return _approve(eng, owner, door.act(eng, "add_bank_account", fields, owner))


def _checking_and_savings(eng, owner):
    first = _add_bank(eng, owner, "Checking")
    assert first["text"] == "Added 1110 Checking.", first
    second = _add_bank(eng, owner, "Savings ..4421", "..4421")
    assert second["text"] == "Added 1120 Savings ..4421.", second


def _rows(card):
    return {row["label"]: row for row in card["rows"]}


def _line_tuples(posted):
    return [(ln["account"], ln["side"], ln["amount"], ln["party"])
            for ln in posted["ledger"][0]["lines"]]


def test_cash_said_shows_the_note_and_posts(books):
    eng, owner = books
    _add_cash(eng, owner)
    card = door.act(eng, "record_expense", {
        "amount": "45.00", "account": "Office Supplies", "paid_from": "cash"}, owner)
    assert card["kind"] == "card", card
    assert card["filled_in"] == [{
        "field": "paid_from", "value": "1110 Cash on Hand", "why": "read_as",
        "text": "'cash' was read as 1110 Cash on Hand."}], card["filled_in"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": "EXP-2026-00001", "amount": "45.00"}
    assert _line_tuples(posted) == [
        ("6300", "debit", "45.00", None), ("1110", "credit", "45.00", None)]


def test_one_word_fit_shows_the_note_and_posts(books):
    eng, owner = books
    _checking_and_savings(eng, owner)
    card = door.act(eng, "record_expense", {
        "amount": "45.00", "account": "Office Supplies",
        "paid_from": "savings", "date": TODAY}, owner)
    assert card["kind"] == "card", card
    assert card["filled_in"] == [{
        "field": "paid_from", "value": "1120 Savings ..4421", "why": "read_as",
        "text": "'savings' was read as 1120 Savings ..4421."}], card["filled_in"]
    assert _rows(card)["Paid from"]["value"] == "1120 Savings ..4421"
    assert {entry["text"] for entry in card["books"]} == {
        "Office Supplies +45.00", "Savings ..4421 -45.00"}
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert _line_tuples(posted) == [
        ("6300", "debit", "45.00", None), ("1120", "credit", "45.00", None)]


def test_dropped_word_fit_shows_the_note(books):
    eng, owner = books
    _checking_and_savings(eng, owner)
    card = door.act(eng, "record_expense", {
        "amount": "45.00", "account": "Office Supplies",
        "paid_from": "savings account", "date": TODAY}, owner)
    assert card["kind"] == "card", card
    assert card["filled_in"] == [{
        "field": "paid_from", "value": "1120 Savings ..4421", "why": "read_as",
        "text": "'savings account' was read as 1120 Savings ..4421."}], card["filled_in"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert _line_tuples(posted) == [
        ("6300", "debit", "45.00", None), ("1120", "credit", "45.00", None)]


def test_whole_name_or_number_shows_no_note(books):
    eng, owner = books
    _checking_and_savings(eng, owner)
    for said in ("1120", "Savings ..4421", "1120 Savings ..4421"):
        card = door.act(eng, "record_expense", {
            "amount": "45.00", "account": "Office Supplies",
            "paid_from": said, "date": TODAY}, owner)
        assert card["kind"] == "card", (said, card)
        assert card["filled_in"] == [], (said, card["filled_in"])
        posted = door.approve(eng, card["card_id"], card["digest"], owner)
        assert posted["kind"] == "posted", (said, posted)
        assert _line_tuples(posted) == [
            ("6300", "debit", "45.00", None), ("1120", "credit", "45.00", None)]


def test_a_fit_that_changes_before_approval_posts_nothing(books):
    eng, owner = books
    _checking_and_savings(eng, owner)
    card = door.act(eng, "record_expense", {
        "amount": "45.00", "account": "Office Supplies",
        "paid_from": "savings", "date": TODAY}, owner)
    assert card["kind"] == "card", card
    third = _add_bank(eng, owner, "Savings ..7788", "..7788")
    assert third["text"] == "Added 1130 Savings ..7788.", third
    out = door.approve(eng, card["card_id"], card["digest"], owner)
    assert out["kind"] != "posted", out
    assert out["text"].startswith(
        "Something changed since that card was made, so nothing was saved: "
        "Which account did you mean by 'savings'? 1120 Savings ..4421, 1130 Savings ..7788"), out
    with eng.connect() as conn:
        assert conn.execute(select(
            m.metadata.tables["purchase_expense"].c.id)).all() == []
