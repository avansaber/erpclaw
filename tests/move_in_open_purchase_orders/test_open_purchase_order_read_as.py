"""An open purchase order for "Elm Bearing", with Elm Bearing Foundry in the books: the card says how it read the
name, and the Yes brings the order in for Elm Bearing Foundry. Ten Circuit Boards at 30.00 are 300.00."""
from __future__ import annotations

from open_purchase_order_books import BOARDS, books, open_order, order_row, run, values  # noqa: F401


def test_an_open_purchase_order_for_a_short_name_says_how_it_read_it(books):
    eng, owner = books
    card, posted = run(eng, owner, open_order(BOARDS, supplier="Elm Bearing"))
    assert {"field": "supplier", "value": "Elm Bearing Foundry", "why": "read_as",
            "text": "You said Elm Bearing. In the books: Elm Bearing Foundry."} in card["filled_in"], card
    assert values(card, "Total") == ["300.00 USD"]
    assert posted["data"] == {"number": "PO-2026-00001", "total": "300.00"}
    assert order_row(eng, "PO-2026-00001")["import_ref"] == "OLD-PO-7"
