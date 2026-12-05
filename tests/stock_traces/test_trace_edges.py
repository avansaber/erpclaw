"""Trace edges through the door: a move, a shared number, unknowns, sales off."""
from __future__ import annotations

from erpclaw_core import door
from erpclaw_core.plugins import disable_plugin
from trace_books import GLASS, MAIN, WIDGET, add_customer, add_item, amounts_of, invoice, receive, trace
from trace_books import trace_books as trace_books  # the shared books fixture

ACME = "Acme Corporation"


def test_lot_moved_between_warehouses_shows_both_legs(trace_books):
    eng, owner = trace_books
    add_item(eng, owner, GLASS, "8.00", lot_tracked=True, lot_required_on="receipt")
    card = door.act(eng, "add_warehouse", {"name": "Leeds"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    goods = receive(eng, owner, [{"item": GLASS, "quantity": "100", "rate": "5.00",
                                  "lot": "A-77", "expiry": "2027-06-30"}])
    card = door.act(eng, "move_stock", {"source": MAIN, "target": "Leeds",
                                        "lines": [{"item": GLASS, "quantity": "30",
                                                   "lot": "A-77"}]}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    move = posted["data"]["number"]
    out = trace(eng, owner, lot="A-77")
    assert out["data"] == {"lot": "A-77", "item": GLASS, "balance": "100"}
    assert amounts_of(out) == [("in", f"{goods['data']['number']} in", "100"),
                               ("out", f"{move} out", "30"),
                               ("in", f"{move} in", "30")]


def test_lot_number_of_two_items_asks_which(trace_books):
    eng, owner = trace_books
    add_item(eng, owner, GLASS, "8.00", lot_tracked=True, lot_required_on="receipt")
    add_item(eng, owner, WIDGET, "12.00", lot_tracked=True)
    receive(eng, owner, [{"item": GLASS, "quantity": "100", "rate": "5.00", "lot": "Z-1"}])
    receive(eng, owner, [{"item": WIDGET, "quantity": "50", "rate": "12.00", "lot": "Z-1"}])
    refused = door.act(eng, "trace_lot", {"lot": "Z-1"}, owner)
    assert refused["kind"] == "refusal" and refused["code"] == "lot_ambiguous", refused
    assert sorted(c["label"] for c in refused["choices"]) == [GLASS, WIDGET]
    out = trace(eng, owner, lot="Z-1", item=WIDGET)
    assert out["data"] == {"lot": "Z-1", "item": WIDGET, "balance": "50"}
    assert out["data"]["lot"] == "Z-1"


def test_unknown_lot_and_serial(trace_books):
    eng, owner = trace_books
    add_item(eng, owner, GLASS, "8.00", lot_tracked=True, lot_required_on="receipt")
    refused = door.act(eng, "trace_lot", {"lot": "NOPE"}, owner)
    assert refused["kind"] == "refusal" and refused["code"] == "lot_unknown", refused
    assert "NOPE" in refused["text"]
    refused = door.act(eng, "get_serial", {"serial": "NOPE"}, owner)
    assert refused["kind"] == "refusal" and refused["code"] == "serial_unknown", refused
    assert "NOPE" in refused["text"]


def test_trace_with_sales_off_names_the_kind_in_words(trace_books):
    eng, owner = trace_books
    add_item(eng, owner, GLASS, "8.00", lot_tracked=True, lot_required_on="receipt")
    add_customer(eng, owner, ACME)
    goods = receive(eng, owner, [{"item": GLASS, "quantity": "100", "rate": "5.00",
                                  "lot": "A-77", "expiry": "2027-06-30"}])
    sale = invoice(eng, owner, ACME, [{"item": GLASS, "quantity": "30", "rate": "8.00"}])
    with eng.begin() as conn:
        disable_plugin(conn, "sales_documents")
        disable_plugin(conn, "year_end")
        disable_plugin(conn, "sales")
    out = trace(eng, owner, lot="A-77")
    assert out["data"] == {"lot": "A-77", "item": GLASS, "balance": "70"}
    assert amounts_of(out) == [("in", f"{goods['data']['number']} in", "100"),
                               ("out", "a sales invoice out", "30")]
    assert "by a sales invoice" in out["text"]
    assert sale["data"]["number"] not in out["text"]
