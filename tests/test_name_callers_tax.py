"""A tax typed as a part of its name is used with a note on the card, on an invoice and on a purchase order:
"VAT" for the only tax "VAT Reduced" reads "You said VAT. In the books: VAT Reduced.\""""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "purchase_orders"))

from erpclaw_core import door  # noqa: E402
from erpclaw_core.common import company_ctx  # noqa: E402

import test_invoice_tax as inv  # noqa: E402
from order_helpers import BOARD, DELIVERY, SUPPLIER, add_supplier, make_stock  # noqa: E402

books = inv.books

NOTE = "You said VAT. In the books: VAT Reduced."


def test_invoice_for_a_part_of_a_tax_name_has_the_note(books):
    eng, owner = books
    inv._add_tax(eng, owner, "VAT Reduced", rate="5")
    card = door.act(eng, "create_invoice", {
        "customer": inv.CUSTOMER,
        "items": [{"item": "Cleaning", "quantity": "3", "taxes": ["VAT"]}]}, owner)
    assert card["kind"] == "card", card
    assert inv._tax_lines(card) == ["VAT Reduced on 270.00 = 13.50"]
    notes = [p for p in card.get("filled_in", []) if p["why"] == "read_as"]
    assert [p["text"] for p in notes] == [NOTE]


def test_purchase_order_for_a_part_of_a_tax_name_has_the_note(engine):
    owner = door.person(engine)
    card = door.act(engine, "add_tax_rate", {"name": "VAT Reduced", "kind": "purchase", "rate": "5"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        add_supplier(ctx)
        make_stock(ctx, BOARD)
    card = door.act(engine, "create_purchase_order", {
        "supplier": SUPPLIER, "delivery_date": DELIVERY,
        "lines": [{"item": BOARD, "quantity": "10", "rate": "30.00", "taxes": ["VAT"]}]}, owner)
    assert card["kind"] == "card", card
    assert ["Tax", "VAT Reduced on 300.00 = 15.00"] in [[r["label"], r["value"]] for r in card["rows"]]
    notes = [p for p in card.get("filled_in", []) if p["why"] == "read_as"]
    assert [p["text"] for p in notes] == [NOTE]


def test_item_tax_for_a_part_of_a_tax_name_has_the_note(engine):
    owner = door.person(engine)
    for name, extra in (("VAT Reduced", {"rate": "5"}),):
        card = door.act(engine, "add_tax_rate", {"name": name, "kind": "sale", **extra}, owner)
        assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    card = door.act(engine, "add_item", {"name": "Candle", "price": "10.00"}, owner)
    assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    card = door.act(engine, "set_item_tax", {"items": ["Candle"], "taxes": [{"tax": "VAT"}]}, owner)
    assert card["kind"] == "card", card
    notes = [p for p in card.get("filled_in", []) if p["why"] == "read_as"]
    assert [p["text"] for p in notes] == [NOTE]
