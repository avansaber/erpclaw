"""Cancelled-only lists, and choices that fit the action.

A list of only cancelled bills says "Nothing is owed on them."; a list
with drafts keeps "None of them is submitted, so nothing is owed on them".
Rule 8: submit_bill and delete_draft_bill offer drafts only, cancel_bill
offers submitted only; when none of those states exists the text names the
state and there are no choices.
"""
from __future__ import annotations

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup

TODAY = "2026-11-17"
SUPPLIER = "City Power"
BILL_DATE = "2026-11-10"
DUE_DATE = "2026-12-10"


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Bill Test Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        card = door.act(eng, "add_supplier", {"name": SUPPLIER}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _record(eng, owner, amount="300.00", submit=True, bill_date=BILL_DATE, due_date=DUE_DATE):
    card = door.act(eng, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "Electricity", "amount": amount}],
        "date": bill_date, "due_date": due_date, "submit": submit}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted["data"]["number"]


def _cancel(eng, owner, number):
    card = door.act(eng, "cancel_bill", {"bill": number}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def test_only_cancelled_bills_say_nothing_is_owed(books):
    eng, owner = books
    first = _record(eng, owner, amount="300.00", submit=True)
    second = _record(eng, owner, amount="250.00", submit=True)
    _cancel(eng, owner, first)
    _cancel(eng, owner, second)
    out = door.act(eng, "list_bills", {"status": "cancelled"}, owner)
    assert out["kind"] == "read", out
    assert out["data"]["count"] == 2, out
    assert "Nothing is owed on them" in out["text"], out
    assert "None of them is submitted" not in out["text"], out
    assert "(2 cancelled bills not counted)." in out["text"], out


def test_list_with_drafts_keeps_its_sentence(books):
    eng, owner = books
    draft = _record(eng, owner, amount="89.50", submit=False)
    cancelled = _record(eng, owner, amount="300.00", submit=True)
    _cancel(eng, owner, cancelled)
    only_drafts = door.act(eng, "list_bills", {"status": "draft"}, owner)
    assert only_drafts["kind"] == "read", only_drafts
    assert "None of them is submitted, so nothing is owed on them" in only_drafts["text"], only_drafts
    everything = door.act(eng, "list_bills", {"status": "all"}, owner)
    assert everything["kind"] == "read", everything
    assert draft in everything["text"] and cancelled in everything["text"], everything
    assert "None of them is submitted, so nothing is owed on them" in everything["text"], everything


def test_submit_with_only_submitted_says_no_draft_bills(books):
    eng, owner = books
    number = _record(eng, owner, amount="300.00", submit=True)
    out = door.act(eng, "submit_bill", {"bill": "BILL-9999"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "bill_unknown", out
    assert out["choices"] == [], out
    assert "no draft bills" in out["text"].lower(), out
    assert number not in out["text"], out


def test_cancel_with_only_drafts_says_no_submitted_bills(books):
    eng, owner = books
    number = _record(eng, owner, amount="50.00", submit=False)
    out = door.act(eng, "cancel_bill", {"bill": "BILL-9999"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "bill_unknown", out
    assert out["choices"] == [], out
    assert "no submitted bills" in out["text"].lower(), out
    assert number not in out["text"], out


def test_delete_offers_drafts_only(books):
    eng, owner = books
    older = _record(eng, owner, amount="111.00", submit=False, bill_date="2025-11-10")
    newer = _record(eng, owner, amount="222.00", submit=False, bill_date=BILL_DATE)
    submitted = _record(eng, owner, amount="333.00", submit=True, bill_date="2026-11-11")
    out = door.act(eng, "delete_draft_bill", {"bill": "BILL-9999"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "bill_unknown", out
    assert out["field"] == "bill", out
    refs = [choice["fields"]["bill"] for choice in out["choices"]]
    assert refs == [newer, older], out
    assert submitted not in refs, out


def test_submit_offers_drafts_only_when_newest_is_submitted(books):
    eng, owner = books
    older = _record(eng, owner, amount="111.00", submit=False, bill_date="2025-11-10")
    newer = _record(eng, owner, amount="222.00", submit=False, bill_date=BILL_DATE)
    submitted = _record(eng, owner, amount="333.00", submit=True, bill_date="2026-11-11")
    out = door.act(eng, "submit_bill", {"bill": "BILL-9999"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "bill_unknown", out
    refs = [choice["fields"]["bill"] for choice in out["choices"]]
    assert refs == [newer, older], out
    assert submitted not in refs, out


def test_exact_numbers_still_return_whatever_the_state(books):
    eng, owner = books
    submitted = _record(eng, owner, amount="300.00", submit=True)
    draft = _record(eng, owner, amount="50.00", submit=False)
    out = door.act(eng, "submit_bill", {"bill": submitted}, owner)
    assert out["kind"] == "refusal" and out["code"] == "not_a_draft", out
    out = door.act(eng, "cancel_bill", {"bill": draft}, owner)
    assert out["kind"] == "refusal" and out["code"] == "is_draft", out
    assert "delete_draft_bill" in out["text"], out
    out = door.act(eng, "delete_draft_bill", {"bill": submitted}, owner)
    assert out["kind"] == "refusal" and out["code"] == "not_a_draft", out
    assert "cancel_bill" in out["text"], out
