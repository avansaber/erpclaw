"""Two open orders brought in, one card each: the cards' figures, the orders with their old numbers and
the quantity delivered before the move, and the stock and the books left as they were."""
from __future__ import annotations

from decimal import Decimal

from open_order_books import (ACTION, books, books_amounts, figures, listed, open_order,  # noqa: F401
                              order_row, postings, run)

D = Decimal


def test_two_open_orders_one_card_each(books):
    b = books
    before = postings(b)
    card, out = run(b, ACTION, open_order("Acme Corporation", [{"item": "Copper Wire", "quantity": "10"}],
                                          "OLD-101"))
    assert figures(card)["Item"] == ["28.00", "280.00"], card.card
    assert figures(card)["Total"] == ["280.00"], card.card
    assert books_amounts(card) == [], card.card
    assert "Nothing posts to the books." in card.card["books"], card.card
    assert card.card.get("filled_in", []) == [], card.card
    assert out.data == {"number": "SO-2026-00001", "total": "280.00"}, out.text
    card, out = run(b, ACTION, open_order(
        "Initech", [{"item": "Circuit Board", "quantity": "8", "delivered_before_move": "3"}], "OLD-102"))
    assert figures(card)["Item"] == ["45.00", "360.00"], card.card
    assert figures(card)["Total"] == ["360.00"], card.card
    assert books_amounts(card) == [], card.card
    assert out.data == {"number": "SO-2026-00002", "total": "360.00"}, out.text
    assert postings(b) == before
    assert b.head("Copper Wire", "Main Warehouse")[0] == D("60")
    assert b.head("Circuit Board", "Main Warehouse")[0] == D("40")


def test_the_orders_list_with_their_old_numbers_and_pre_move_quantities(books):
    b = books
    run(b, ACTION, open_order("Acme Corporation", [{"item": "Copper Wire", "quantity": "10"}], "OLD-101"))
    run(b, ACTION, open_order(
        "Initech", [{"item": "Circuit Board", "quantity": "8", "delivered_before_move": "3"}], "OLD-102"))
    data = listed(b)
    assert data["count"] == 2, data
    first, second = data["rows"]
    assert (first["number"], first["customer"], first["status"], first["revision"], first["delivery_date"],
            first["total"], first["net"], first["discount"], first["import_ref"]) == (
        "SO-2026-00001", "Acme Corporation", "submitted", 1, "2026-11-20", "280.00", "280.00", "0.00", "OLD-101")
    assert first["lines"] == [{"line": 1, "item": "Copper Wire", "ordered": "10", "delivered": "0",
                               "invoiced": "0", "due": "10", "pre_move": "0"}], first
    assert (second["number"], second["customer"], second["status"], second["total"], second["import_ref"]) == (
        "SO-2026-00002", "Initech", "partly_delivered", "360.00", "OLD-102")
    assert second["lines"] == [{"line": 1, "item": "Circuit Board", "ordered": "8", "delivered": "3",
                                "invoiced": "0", "due": "5", "pre_move": "3"}], second
    assert order_row(b, "SO-2026-00002")["operation_key"] is None
