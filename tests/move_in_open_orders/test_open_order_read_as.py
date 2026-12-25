"""An open order for "Smith", with only Smith & Sons in the books: the card says how it read the name, and the
Yes brings the order in for Smith & Sons. Copper Wire is 28.00: ten units are 280.00."""
from __future__ import annotations

from open_order_books import ACTION, books, figures, listed, open_order, run  # noqa: F401


def test_an_open_order_for_a_short_name_says_how_it_read_it(books):
    b = books
    b.customer("Smith & Sons")
    card, out = run(b, ACTION, open_order("Smith", [{"item": "Copper Wire", "quantity": "10"}], "OLD-201"))
    assert {"field": "customer", "value": "Smith & Sons", "why": "read_as",
            "text": "You said Smith. In the books: Smith & Sons."} in card.card["filled_in"], card.card
    assert figures(card)["Total"] == ["280.00"], card.card
    assert out.data == {"number": "SO-2026-00001", "total": "280.00"}, out.text
    assert listed(b)["rows"][0]["customer"] == "Smith & Sons"
