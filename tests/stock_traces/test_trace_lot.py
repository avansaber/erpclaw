"""Lot traces through the door: a receipt, a first-expiry sale, two sales, an expired lot."""
from __future__ import annotations

from erpclaw_core import door
from trace_books import GLASS, MAIN, add_customer, add_item, amounts_of, invoice, receive, trace
from trace_books import trace_books as trace_books  # the shared books fixture

ACME = "Acme Corporation"
HOOLI = "Hooli"


def _glass(eng, owner):
    add_item(eng, owner, GLASS, "8.00", lot_tracked=True, lot_required_on="receipt")


def test_trace_after_one_receipt(trace_books):
    eng, owner = trace_books
    _glass(eng, owner)
    posted = receive(eng, owner, [{"item": GLASS, "quantity": "100", "rate": "5.00",
                                   "lot": "A-77", "expiry": "2027-06-30"}])
    out = trace(eng, owner, lot="A-77")
    assert out["data"] == {"lot": "A-77", "item": GLASS, "balance": "100"}
    assert amounts_of(out) == [("in", f"{posted['data']['number']} in", "100")]
    assert "Lot A-77 of Glass Jar, expiring 30 Jun 2027" in out["text"]
    assert "100 on hand" in out["text"]
    assert "Open each invoice" not in out["text"]


def test_trace_after_a_first_expiry_sale(trace_books):
    eng, owner = trace_books
    _glass(eng, owner)
    add_customer(eng, owner, ACME)
    first = receive(eng, owner, [{"item": GLASS, "quantity": "100", "rate": "5.00",
                                  "lot": "A-77", "expiry": "2027-06-30"}])
    second = receive(eng, owner, [{"item": GLASS, "quantity": "100", "rate": "5.00",
                                   "lot": "B-12", "expiry": "2027-03-31"}])
    sale = invoice(eng, owner, ACME, [{"item": GLASS, "quantity": "120", "rate": "8.00"}])
    gr1, gr2, inv = first["data"]["number"], second["data"]["number"], sale["data"]["number"]
    sooner = trace(eng, owner, lot="B-12")
    assert sooner["data"] == {"lot": "B-12", "item": GLASS, "balance": "0"}
    assert amounts_of(sooner) == [("in", f"{gr2} in", "100"), ("out", f"{inv} out", "100")]
    later = trace(eng, owner, lot="A-77")
    assert later["data"] == {"lot": "A-77", "item": GLASS, "balance": "80"}
    assert amounts_of(later) == [("in", f"{gr1} in", "100"), ("out", f"{inv} out", "20")]
    assert "Open each invoice for its customer" in later["text"]


def test_trace_after_two_sales(trace_books):
    eng, owner = trace_books
    _glass(eng, owner)
    add_customer(eng, owner, ACME)
    add_customer(eng, owner, HOOLI)
    goods = receive(eng, owner, [{"item": GLASS, "quantity": "100", "rate": "5.00",
                                  "lot": "A-77", "expiry": "2027-06-30"}])
    first = invoice(eng, owner, ACME, [{"item": GLASS, "quantity": "30", "rate": "8.00"}])
    second = invoice(eng, owner, HOOLI, [{"item": GLASS, "quantity": "20", "rate": "8.00"}])
    out = trace(eng, owner, lot="A-77")
    assert out["data"] == {"lot": "A-77", "item": GLASS, "balance": "50"}
    assert amounts_of(out) == [("in", f"{goods['data']['number']} in", "100"),
                               ("out", f"{first['data']['number']} out", "30"),
                               ("out", f"{second['data']['number']} out", "20")]
    assert out["text"].startswith("Lot A-77 of Glass Jar, expiring 30 Jun 2027: ")
    assert out["text"].count(" by ") == 3


def test_expired_lot_refused_and_still_traced(trace_books):
    eng, owner = trace_books
    _glass(eng, owner)
    add_customer(eng, owner, ACME)
    old = receive(eng, owner, [{"item": GLASS, "quantity": "50", "rate": "5.00",
                                "lot": "OLD-1", "expiry": "2026-01-01"}])
    receive(eng, owner, [{"item": GLASS, "quantity": "50", "rate": "5.00",
                          "lot": "NEW-9", "expiry": "2027-12-31"}])
    refused = door.act(eng, "create_invoice", {
        "customer": ACME, "items": [{"item": GLASS, "quantity": "60", "rate": "8.00"}]}, owner)
    assert refused["kind"] == "refusal" and refused["code"] == "expired_lot", refused
    assert "OLD-1" in refused["text"]
    out = trace(eng, owner, lot="OLD-1")
    assert out["data"] == {"lot": "OLD-1", "item": GLASS, "balance": "50"}
    assert amounts_of(out) == [("in", f"{old['data']['number']} in", "50")]
