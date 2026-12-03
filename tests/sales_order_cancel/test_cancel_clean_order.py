"""Cancel a clean sales order through the door.

The card shows the order with its customer, total and delivery date, states the total as its approval amount
and posts nothing; the approval marks the order cancelled with the day, and the order stays in the list beside
the order that follows it.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core import models as m

from cancel_books import CANCEL, books, order_row, order_rows, play, take_order  # noqa: F401

D = Decimal


def test_cancel_a_clean_order(books, monkeypatch):
    eng, owner, company = books
    number = take_order(eng, owner, monkeypatch, "Acme Corporation", "Motor Housing Unit", "1", "2026-11-25")
    card, posted = play(eng, owner, CANCEL, {"order": number}, monkeypatch)
    assert card["title"] == "Cancel a sales order"
    assert [(r["label"], r["value"], r["amounts"]) for r in card["rows"]] == [
        ("Company", "Copperfield Supply", []), ("Order", "SO-2026-00001", []),
        ("Customer", "Acme Corporation", []), ("Total", "120.00 USD", ["120.00"]),
        ("Delivery date", "25 Nov 2026", [])]
    assert card["books"] == [
        {"text": "Nothing posts to the books: the order stays in the list, marked cancelled.", "amount": None}]
    assert card["filled_in"] == []
    assert posted["text"] == "Cancelled sales order SO-2026-00001 for Acme Corporation (120.00 USD)."
    assert posted["data"] == {"number": "SO-2026-00001", "status": "cancelled"}
    assert posted["amounts"] == [{"what": "total", "of": "SO-2026-00001", "value": "120.00", "currency": "USD"}]
    assert posted["ledger"] == []
    row = order_row(eng, "SO-2026-00001")
    assert (row["status"], row["cancelled_at"], row["total"]) == ("cancelled", date(2026, 11, 15), D("120.00"))
    with eng.connect() as conn:
        postings = conn.execute(select(m.posting.c.id).where(m.posting.c.company_id == company)).all()
    assert postings == []  # the order and its cancel post nothing


def test_a_cancelled_order_stays_listed_beside_a_new_order(books, monkeypatch):
    eng, owner, _company = books
    take_order(eng, owner, monkeypatch, "Acme Corporation", "Motor Housing Unit", "1", "2026-11-25")
    play(eng, owner, CANCEL, {"order": "SO-2026-00001"}, monkeypatch)
    take_order(eng, owner, monkeypatch, "Acme Corporation", "Motor Housing Unit", "1", "2026-11-26")
    assert [(o["number"], o["status"], o["cancelled_at"], o["total"]) for o in order_rows(eng)] == [
        ("SO-2026-00001", "cancelled", date(2026, 11, 15), D("120.00")),
        ("SO-2026-00002", "submitted", None, D("120.00"))]
    listed = door.act(eng, "list_sales_orders", {"status": "all"}, owner)
    assert listed["kind"] == "read", listed
    assert [(r["number"], r["status"]) for r in listed["data"]["rows"]] == [
        ("SO-2026-00001", "cancelled"), ("SO-2026-00002", "submitted")]
    open_now = door.act(eng, "list_sales_orders", {}, owner)
    assert [r["number"] for r in open_now["data"]["rows"]] == ["SO-2026-00002"]


def test_the_cancel_day_is_the_card_day(books, monkeypatch):
    eng, owner, _company = books
    take_order(eng, owner, monkeypatch, "Hooli", "Copper Wire", "3", "2026-11-30")
    play(eng, owner, CANCEL, {"order": "SO-2026-00001"}, monkeypatch, day="2026-11-18")
    assert order_row(eng, "SO-2026-00001")["cancelled_at"] == date(2026, 11, 18)
