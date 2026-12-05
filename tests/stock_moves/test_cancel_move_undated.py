"""Cancelling a stock movement with no date: the reversal takes today, and the card names it under filled_in."""
from decimal import Decimal

from erpclaw_stock.cancellation import CancelStockMovement

import move_books as mb

D = Decimal
MOVE = {"source": "Main Warehouse", "target": "Leeds", "lines": [{"item": "Widget", "quantity": "30"}]}
NUMBER = "MV-2026-00001"
TODAY_TEXT = f"{mb.TODAY}: you did not send date, so today is used."


def _moved(engine, name):
    books = mb.make_books(engine, name, receipts=[("@item:widget", "100", "12.00")])
    mb.play(books, MOVE)
    return books


def test_the_date_may_be_left_out_of_the_input():
    assert CancelStockMovement(document=NUMBER).date is None
    assert CancelStockMovement.model_json_schema()["required"] == ["document"]


def test_an_undated_cancel_takes_today_and_names_it(engine):
    books = _moved(engine, "undated cancel")
    inv = mb.account_number(books, "@acct:inv")
    card, out = mb.play(books, {"document": NUMBER}, "cancel_stock_movement")
    assert card.card["filled_in"] == [{"field": "date", "value": mb.TODAY, "why": "today", "text": TODAY_TEXT}]
    assert mb.lines(card)["Reversal date"] == "26 Oct 2026"
    assert mb.figures(card, "Widget") == ["30", "360.00"]
    assert mb.figures(card, "Total") == ["360.00"]
    assert mb.book_figures(card) == ["360.00", "360.00"]
    assert out.text == (f"Cancelled {NUMBER} with reversal entries dated 26 Oct 2026; 360.00 USD of stock value "
                        "is reversed.")
    assert out.data["number"] == NUMBER
    assert out.data["posting_date"] == mb.TODAY
    assert mb.held(books, "@item:widget", mb.MAIN) == ("100", D("1200.00"))
    assert mb.held(books, "@item:widget", mb.LEEDS) == ("0", D("0.00"))
    assert sorted(mb.posted(books, NUMBER, reversal=True)) == [(inv, "credit", D("360.00")),
                                                               (inv, "debit", D("360.00"))]
    mb.verified(books)


def test_a_sent_date_is_not_filled_in(engine):
    books = _moved(engine, "dated cancel")
    card, out = mb.play(books, {"document": NUMBER, "date": mb.TODAY}, "cancel_stock_movement")
    assert "filled_in" not in card.card
    assert mb.lines(card)["Reversal date"] == "26 Oct 2026"
    assert out.data["posting_date"] == mb.TODAY
