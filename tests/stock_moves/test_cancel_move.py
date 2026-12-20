"""Cancelling a move: its card in the move's shape, both heads back, the posting reversed, and once only."""
from decimal import Decimal

import pytest

from erpclaw_core.common import Refusal

import move_books as mb
from conftest import file_books


D = Decimal
MOVE = {"source": "Main Warehouse", "target": "Leeds", "lines": [{"item": "Widget", "quantity": "30"}]}
CANCEL = {"document": "MV-2026-00001", "date": mb.TODAY}


@pytest.fixture
def moved(engine):
    engine = file_books(engine)
    books = mb.make_books(engine, "cancel move", receipts=[("@item:widget", "100", "12.00")])
    mb.play(books, MOVE)
    return books


def test_the_cancel_brings_the_goods_back_at_the_value_they_moved_with(moved):
    inv = mb.account_number(moved, "@acct:inv")
    card, out = mb.play(moved, CANCEL, "cancel_stock_movement")
    assert card.card["title"] == "Cancel stock move MV-2026-00001"
    lines = mb.lines(card)
    assert lines["Widget"] == "30 unit back from Leeds to Main Warehouse: 360.00 USD"
    assert lines["Total"] == "360.00 USD"
    assert mb.figures(card, "Widget") == ["30", "360.00"]
    assert mb.figures(card, "Total") == ["360.00"]
    assert mb.book_figures(card) == ["360.00", "360.00"]
    assert out.text == ("Cancelled MV-2026-00001 with reversal entries dated 26 Oct 2026; 360.00 USD of stock value "
                        "is reversed.")
    assert out.data["number"] == "MV-2026-00001"
    assert mb.held(moved, "@item:widget", mb.MAIN) == ("100", D("1200.00"))
    assert mb.held(moved, "@item:widget", mb.LEEDS) == ("0", D("0.00"))
    assert sorted(mb.posted(moved, "MV-2026-00001", reversal=True)) == [(inv, "credit", D("360.00")),
                                                                         (inv, "debit", D("360.00"))]
    mb.verified(moved)


def test_a_move_is_cancelled_once(moved):
    mb.play(moved, CANCEL, "cancel_stock_movement")
    with pytest.raises(Refusal) as caught:
        mb.propose(moved, CANCEL, "cancel_stock_movement")
    assert caught.value.code == "already_cancelled"
    assert caught.value.message == "MV-2026-00001 is already cancelled."


def test_stock_moved_since_at_either_end_refuses(moved):
    mb.play(moved, {"source": "Leeds", "target": "Main Warehouse", "lines": [{"item": "Widget", "quantity": "5"}]})
    with pytest.raises(Refusal) as caught:
        mb.propose(moved, CANCEL, "cancel_stock_movement")
    assert caught.value.code == "not_latest"
    assert caught.value.message == "Stock has moved since this move; move it back instead."
    assert "points_to" not in caught.value.data
