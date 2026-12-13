"""A paying account read by word shows its note on the goods received card."""
from __future__ import annotations

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup

TODAY = "2026-11-15"
SUPPLIER = "Elm Bearing Foundry"
ITEM = "Circuit Board"
WAREHOUSE = "Main Warehouse"

BASE = {
    "supplier": SUPPLIER, "date": TODAY, "warehouse": WAREHOUSE,
    "lines": [{"item": ITEM, "quantity": "10", "rate": "30.00"}],
    "settlement": "paid_now"}


@pytest.fixture
def paid_books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Paid Note Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        posted = door.approve(eng, card["card_id"], card["digest"], owner)
        assert posted["kind"] == "posted", posted
        card = door.act(eng, "add_supplier", {"name": SUPPLIER}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        card = door.act(eng, "add_item", {"name": ITEM, "price": "45.00",
                                         "unit": "each", "kind": "stock",
                                         "valuation_method": "fifo"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _approve(eng, owner, card):
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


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


def _base(**changes):
    fields = dict(BASE)
    fields["lines"] = [dict(BASE["lines"][0])]
    fields.update(changes)
    return fields


def test_paid_now_word_fit_shows_the_note_and_posts(paid_books):
    eng, owner = paid_books
    _checking_and_savings(eng, owner)
    card = door.act(eng, "record_goods_received",
                    _base(paid_from="savings"), owner)
    assert card["kind"] == "card", card
    assert card["filled_in"] == [{
        "field": "paid_from", "value": "1120 Savings ..4421", "why": "read_as",
        "text": "'savings' was read as 1120 Savings ..4421."}], card["filled_in"]
    assert _rows(card)["Settlement"]["value"] == "Paid from Savings ..4421 (1120)"
    assert [book["amount"] for book in card["books"]] == ["300.00", "300.00"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"]["number"] == "GR-2026-00001"
    assert posted["ledger"][0]["lines"] == [
        {"account": "1300", "name": "Inventory", "side": "debit",
         "amount": "300.00", "party": None},
        {"account": "1120", "name": "Savings ..4421", "side": "credit",
         "amount": "300.00", "party": None}]


def test_note_sits_beside_the_date_and_warehouse_defaults(paid_books):
    eng, owner = paid_books
    _checking_and_savings(eng, owner)
    fields = _base(paid_from="savings account")
    del fields["date"]
    del fields["warehouse"]
    card = door.act(eng, "record_goods_received", fields, owner)
    assert card["kind"] == "card", card
    assert {entry["field"]: entry["value"] for entry in card["filled_in"]} == {
        "date": TODAY, "warehouse": WAREHOUSE,
        "paid_from": "1120 Savings ..4421"}, card["filled_in"]
    assert len(card["filled_in"]) == 3
    paid = [entry for entry in card["filled_in"] if entry["field"] == "paid_from"][0]
    assert paid["text"] == "'savings account' was read as 1120 Savings ..4421."
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"]["number"] == "GR-2026-00001"
    credit = posted["ledger"][0]["lines"][1]
    assert credit["account"] == "1120" and credit["side"] == "credit"


def test_whole_name_or_number_shows_no_note(paid_books):
    eng, owner = paid_books
    _checking_and_savings(eng, owner)
    for said in ("1120", "Savings ..4421"):
        card = door.act(eng, "record_goods_received",
                        _base(paid_from=said), owner)
        assert card["kind"] == "card", (said, card)
        assert card["filled_in"] == [], (said, card["filled_in"])
        posted = door.approve(eng, card["card_id"], card["digest"], owner)
        assert posted["kind"] == "posted", (said, posted)
        credit = posted["ledger"][0]["lines"][1]
        assert credit["account"] == "1120" and credit["side"] == "credit"


def test_still_owed_with_a_paying_account_is_refused(paid_books):
    eng, owner = paid_books
    _checking_and_savings(eng, owner)
    out = door.act(eng, "record_goods_received",
                   _base(settlement="still_owed", paid_from="savings"), owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "goods_received_settlement", out
    assert out["text"] == "A delivery still owed cannot also name a paying account.", out


def test_ambiguous_paying_account_offers_usable_choices(paid_books):
    eng, owner = paid_books
    _checking_and_savings(eng, owner)
    third = _add_bank(eng, owner, "Savings ..7788", "..7788")
    assert third["text"] == "Added 1130 Savings ..7788.", third
    out = door.act(eng, "record_goods_received",
                   _base(paid_from="savings"), owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "account_ambiguous", out
    assert out["field"] == "paid_from", out
    assert out["choices"] == [
        {"label": "1120 Savings ..4421",
         "fields": {"paid_from": "1120 Savings ..4421"}},
        {"label": "1130 Savings ..7788",
         "fields": {"paid_from": "1130 Savings ..7788"}}], out
    fields = _base()
    fields.update(out["choices"][0]["fields"])
    card = door.act(eng, "record_goods_received", fields, owner)
    assert card["kind"] == "card", card
    assert [entry for entry in card["filled_in"]
            if entry["why"] == "read_as"] == [], card["filled_in"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
