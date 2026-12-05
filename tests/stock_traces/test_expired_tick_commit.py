"""A sale ticked to use an expired lot: the card shows the expired lot taken first, and its approval posts.

The invoice and the sales order's delivery each carry the line's expired-lot tick from the card to the commit,
so the commit takes the lots the card showed (50 of OLD-1, past its expiry, then 10 of NEW-9) instead of refusing
`expired_lot`. A line without the tick is refused at the card, as before.
"""
from __future__ import annotations

from erpclaw_core import door
from trace_books import GLASS, WIDGET, add_customer, add_item, amounts_of, receive, trace
from trace_books import trace_books as trace_books  # the shared books fixture

ACME = "Acme Corporation"
OLD_ROW = ("Lot OLD-1", "50 each from lot OLD-1, expiring 1 Jan 2026")
NEW_ROW = ("Lot NEW-9", "10 each from lot NEW-9, expiring 31 Dec 2027")


def _expired_and_fresh(eng, owner) -> tuple[str, str]:
    """Glass Jar by lot: 50 in OLD-1, past its expiry on the books' day, and 50 in NEW-9; the receipts' numbers."""
    add_item(eng, owner, GLASS, "8.00", lot_tracked=True, lot_required_on="receipt")
    add_customer(eng, owner, ACME)
    old = receive(eng, owner, [{"item": GLASS, "quantity": "50", "rate": "5.00",
                               "lot": "OLD-1", "expiry": "2026-01-01"}])
    new = receive(eng, owner, [{"item": GLASS, "quantity": "50", "rate": "5.00",
                               "lot": "NEW-9", "expiry": "2027-12-31"}])
    return old["data"]["number"], new["data"]["number"]


def _card(eng, owner, capability: str, fields: dict) -> dict:
    card = door.act(eng, capability, fields, owner)
    assert card["kind"] == "card", card
    return card


def _approved(eng, owner, card: dict) -> dict:
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _lot_rows(card: dict) -> list[tuple[str, str]]:
    return [(row["label"], row["value"]) for row in card["rows"] if row["label"].startswith("Lot ")]


def _cost_of_goods(posted: dict) -> list[tuple[str, str, str]]:
    """The posting's lines on cost of goods sold and inventory, as (account name, side, amount)."""
    return sorted((ln["name"], ln["side"], ln["amount"]) for p in posted["ledger"] for ln in p["lines"]
                  if ln["name"] in ("Cost of Goods Sold", "Inventory"))


def _lots_after(eng, owner, sold_number: str, old_gr: str, new_gr: str) -> None:
    """OLD-1 is empty and NEW-9 holds 40: the sale took 50 and 10, as the card showed."""
    old = trace(eng, owner, lot="OLD-1")
    assert old["data"] == {"lot": "OLD-1", "item": GLASS, "balance": "0"}
    assert amounts_of(old) == [("in", f"{old_gr} in", "50"), ("out", f"{sold_number} out", "50")]
    new = trace(eng, owner, lot="NEW-9")
    assert new["data"] == {"lot": "NEW-9", "item": GLASS, "balance": "40"}
    assert amounts_of(new) == [("in", f"{new_gr} in", "50"), ("out", f"{sold_number} out", "10")]


def test_a_ticked_invoice_takes_the_expired_lot_the_card_showed_and_posts(trace_books):
    eng, owner = trace_books
    old_gr, new_gr = _expired_and_fresh(eng, owner)
    card = _card(eng, owner, "create_invoice", {"customer": ACME, "items": [
        {"item": GLASS, "quantity": "60", "rate": "8.00", "use_expired_lot": True}]})
    assert _lot_rows(card) == [OLD_ROW, NEW_ROW]
    posted = _approved(eng, owner, card)
    assert _cost_of_goods(posted) == [("Cost of Goods Sold", "debit", "300.00"), ("Inventory", "credit", "300.00")]
    _lots_after(eng, owner, posted["data"]["number"], old_gr, new_gr)


def test_the_tick_goes_to_its_own_line_of_the_invoice(trace_books):
    eng, owner = trace_books
    old_gr, new_gr = _expired_and_fresh(eng, owner)
    add_item(eng, owner, WIDGET, "20.00")
    receive(eng, owner, [{"item": WIDGET, "quantity": "10", "rate": "12.00"}])
    card = _card(eng, owner, "create_invoice", {"customer": ACME, "items": [
        {"item": WIDGET, "quantity": "2", "rate": "20.00"},
        {"item": GLASS, "quantity": "60", "rate": "8.00", "use_expired_lot": True}]})
    assert _lot_rows(card) == [OLD_ROW, NEW_ROW]
    posted = _approved(eng, owner, card)
    assert _cost_of_goods(posted) == [("Cost of Goods Sold", "debit", "324.00"), ("Inventory", "credit", "324.00")]
    _lots_after(eng, owner, posted["data"]["number"], old_gr, new_gr)


def test_an_unticked_invoice_is_still_refused_at_the_card(trace_books):
    eng, owner = trace_books
    _expired_and_fresh(eng, owner)
    refused = door.act(eng, "create_invoice", {"customer": ACME, "items": [
        {"item": GLASS, "quantity": "60", "rate": "8.00"}]}, owner)
    assert refused["kind"] == "refusal" and refused["code"] == "expired_lot", refused
    assert "OLD-1" in refused["text"]


def test_a_ticked_delivery_takes_the_expired_lot_the_card_showed_and_posts(trace_books):
    eng, owner = trace_books
    old_gr, new_gr = _expired_and_fresh(eng, owner)
    order = _approved(eng, owner, _card(eng, owner, "create_sales_order", {
        "customer": ACME, "items": [{"item": GLASS, "quantity": "60"}], "delivery_date": "2026-11-30"}))
    card = _card(eng, owner, "deliver_order", {"order": order["data"]["number"], "items": [
        {"item": GLASS, "quantity": "60", "use_expired_lot": True}]})
    assert _lot_rows(card) == [OLD_ROW, NEW_ROW]
    posted = _approved(eng, owner, card)
    assert _cost_of_goods(posted) == [("Cost of Goods Sold", "debit", "300.00"), ("Inventory", "credit", "300.00")]
    _lots_after(eng, owner, posted["data"]["number"], old_gr, new_gr)
