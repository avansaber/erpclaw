"""The card of an invoice in a foreign currency for goods says what cannot be done later, and that is true.

A foreign invoice cannot be credited, discounted or written off yet, and once the stock of one of its items moves
again it cannot be cancelled either. The card says so before the yes, only for goods in a foreign currency.
"""
from __future__ import annotations

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core.common import company_ctx

TODAY = "2026-11-15"
WORDS = ("This invoice is in EUR and has goods. ERPClaw cannot yet give a credit note, a discount or a write-off "
         "for an invoice in a foreign currency. You can cancel it only until the stock of one of its items moves "
         "again. Check the lines before you click Yes, go ahead.")


def _play(eng, owner, action, fields):
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


@pytest.fixture
def books(monkeypatch, tmp_path):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    replay = tmp_path / "replay_empty" / "api.frankfurter.dev"
    replay.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay_empty"))
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _play(eng, owner, "set_up_company", {
            "name": "Foreign Goods Co", "currency": "USD", "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"})
        _play(eng, owner, "add_customer", {"name": "Berlin Dental"})
        _play(eng, owner, "add_supplier", {"name": "Supply Co"})
        _play(eng, owner, "add_item", {"name": "Checkup", "price": "50.00"})
        from erpclaw_stock import service as stock
        with eng.begin() as conn:
            stock.create_warehouse(company_ctx(conn), "Main Store", default=True)
        _play(eng, owner, "add_item", {"name": "Bearing", "price": "28.00", "unit": "each", "kind": "stock"})
        _play(eng, owner, "record_goods_received", {
            "supplier": "Supply Co", "warehouse": "Main Store", "settlement": "still_owed",
            "lines": [{"item": "Bearing", "quantity": "10", "rate": "12.00"}]})
        _play(eng, owner, "set_exchange_rate", {"currency": "EUR", "rate": "1.085", "date": "2026-11-05"})
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _warnings(card):
    return [w if isinstance(w, str) else w.get("text") for w in card.get("warnings", [])]


def _invoice_card(eng, owner, item, currency):
    fields = {"customer": "Berlin Dental",
              "items": [{"item": item, "quantity": "2", "rate": "40.00"}]}
    if currency:
        fields["currency"] = currency
    card = door.act(eng, "create_invoice", fields, owner)
    assert card["kind"] == "card", card
    return card


def test_the_card_of_a_foreign_invoice_for_goods_says_what_cannot_be_done_later(books):
    eng, owner = books
    assert WORDS in _warnings(_invoice_card(eng, owner, "Bearing", "EUR"))


def test_no_such_words_on_a_foreign_invoice_for_a_service_or_a_home_invoice_for_goods(books):
    eng, owner = books
    assert WORDS not in _warnings(_invoice_card(eng, owner, "Checkup", "EUR"))
    assert WORDS not in _warnings(_invoice_card(eng, owner, "Bearing", None))


def test_what_the_card_says_is_true_after_the_stock_moves(books):
    eng, owner = books
    _play(eng, owner, "create_invoice", {"customer": "Berlin Dental", "currency": "EUR",
          "items": [{"item": "Bearing", "quantity": "2", "rate": "40.00"}]})
    number = "INV-2026-00001"
    # the stock of the item moves again: a sale in the books' own currency
    _play(eng, owner, "create_invoice", {"customer": "Berlin Dental",
          "items": [{"item": "Bearing", "quantity": "1", "rate": "28.00"}]})
    cancel = door.act(eng, "cancel_invoice", {"invoice": number}, owner)
    assert cancel["kind"] == "refusal" and cancel["code"] == "not_latest", cancel
    credit = door.act(eng, "create_credit_note", {"invoice": number, "everything": True}, owner)
    assert credit["kind"] == "refusal" and credit["code"] == "foreign_credit_unsupported", credit
    written = door.act(eng, "write_off_invoice", {"invoice": number, "amount": "10.00"}, owner)
    assert written["kind"] == "refusal" and written["code"] == "foreign_writeoff_unsupported", written
