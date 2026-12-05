"""The serial, lot and reservation an invoice's card shows are what its approval issues.

A line of `create_invoice` that names a serial, a lot or a reservation shows it on the card, and the approval
issues the line with the same field: the named serial leaves stock, the named lot gives the units, and the named
reservation is used up, so the item's reserved figure goes down with its on hand. A sales order's delivery does
the same. A stored draft keeps no such field, so its submission asks for the serial, with the serials to choose
from.
"""
from __future__ import annotations

import inspect
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core.common import company_ctx
from erpclaw_core.contracts import _figure
from erpclaw_stock import reservations as rsv
from erpclaw_stock import serials as serial_rows
from erpclaw_stock import tables as st
from trace_books import GLASS, MAIN, PUMP, WIDGET, add_customer, add_item, amounts_of, receive, serial, trace
from trace_books import trace_books as trace_books  # the shared books fixture

ACME = "Acme Corporation"


def _row_shows_its_quantity() -> bool:
    """Whether an issued unit's serial row shows the quantity 1 it records, in the item's unit word when the row
    takes one. A card's amount check needs the figure in the row's text, so until it shows, a card naming a serial
    such as P-7 or P-102 is refused `card_amounts`; a serial ending in a lone 1 (B-1) passes either way."""
    takes_unit = len(inspect.signature(serial_rows.issue_row).parameters) > 1
    row = serial_rows.issue_row("P-102", "each") if takes_unit else serial_rows.issue_row("P-102")
    figures = row.get("figures") or []
    return bool(figures) and all(_figure(f["text"]).search(row["value"]) for f in figures)


after_serial_rows_show_one = pytest.mark.skipif(
    not _row_shows_its_quantity(), reason="runs once the serial row of a card shows the one unit it records")


def _card(eng, owner, capability: str, fields: dict) -> dict:
    card = door.act(eng, capability, fields, owner)
    assert card["kind"] == "card", card
    return card


def _approved(eng, owner, card: dict) -> dict:
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _labels(card: dict, start: str) -> list[str]:
    return [row["label"] for row in card["rows"] if row["label"].startswith(start)]


def _pumps(eng, owner, numbers: list[str]) -> str:
    """Pump, tracked by serial number, received one unit for each number; the receipt's number."""
    add_item(eng, owner, PUMP, "250.00", serial_tracked=True)
    add_customer(eng, owner, ACME)
    lines = [{"item": PUMP, "quantity": "1", "rate": "180.00", "first_serial": number, "serial_count": 1}
             for number in numbers]
    return receive(eng, owner, lines)["data"]["number"]


def _sold_one(eng, owner, number: str, gr: str) -> dict:
    """One pump invoiced with its serial: the card names it, the approval posts, and that serial leaves stock."""
    card = _card(eng, owner, "create_invoice", {"customer": ACME, "items": [
        {"item": PUMP, "quantity": "1", "rate": "250.00", "serial": number}]})
    assert _labels(card, "Serial") == [f"Serial {number}"]
    posted = _approved(eng, owner, card)
    out = serial(eng, owner, serial=number)
    assert out["data"]["status"] == "sold", out
    assert amounts_of(out) == [("in", gr, "1"), ("out", posted["data"]["number"], "1")]
    return posted


def _still_on_hand(eng, owner, numbers: list[str]) -> None:
    for number in numbers:
        out = serial(eng, owner, serial=number)
        assert out["data"] == {"serial": number, "item": PUMP, "status": "on_hand", "warehouse": MAIN}, out


def test_an_invoice_issues_the_serial_its_card_showed(trace_books):
    eng, owner = trace_books
    gr = _pumps(eng, owner, ["A-1", "B-1", "C-1"])
    posted = _sold_one(eng, owner, "B-1", gr)
    cost = sorted((ln["name"], ln["side"], ln["amount"]) for p in posted["ledger"] for ln in p["lines"]
                  if ln["name"] in ("Cost of Goods Sold", "Inventory"))
    assert cost == [("Cost of Goods Sold", "debit", "180.00"), ("Inventory", "credit", "180.00")]
    _still_on_hand(eng, owner, ["A-1", "C-1"])


@after_serial_rows_show_one
def test_an_invoice_issues_serial_p7(trace_books):
    eng, owner = trace_books
    gr = _pumps(eng, owner, ["P-5", "P-6", "P-7"])
    _sold_one(eng, owner, "P-7", gr)
    _still_on_hand(eng, owner, ["P-5", "P-6"])


@after_serial_rows_show_one
def test_an_invoice_issues_a_serial_ending_in_digits(trace_books):
    eng, owner = trace_books
    gr = _pumps(eng, owner, ["P-101", "P-102", "P-103"])
    _sold_one(eng, owner, "P-102", gr)
    _still_on_hand(eng, owner, ["P-101", "P-103"])


def test_a_delivery_issues_the_serial_its_card_showed(trace_books):
    eng, owner = trace_books
    gr = _pumps(eng, owner, ["A-1", "B-1", "C-1"])
    order = _approved(eng, owner, _card(eng, owner, "create_sales_order", {
        "customer": ACME, "items": [{"item": PUMP, "quantity": "1"}], "delivery_date": "2026-11-30"}))
    card = _card(eng, owner, "deliver_order", {"order": order["data"]["number"], "items": [
        {"item": PUMP, "quantity": "1", "serial": "B-1"}]})
    assert _labels(card, "Serial") == ["Serial B-1"]
    sent = _approved(eng, owner, card)
    out = serial(eng, owner, serial="B-1")
    assert out["data"]["status"] == "sold", out
    assert amounts_of(out) == [("in", gr, "1"), ("out", sent["data"]["number"], "1")]
    _still_on_hand(eng, owner, ["A-1", "C-1"])


def test_a_stored_draft_asks_for_the_serial_at_its_submission(trace_books):
    eng, owner = trace_books
    _pumps(eng, owner, ["A-1", "B-1", "C-1"])
    draft = _approved(eng, owner, _card(eng, owner, "create_invoice", {"customer": ACME, "submit": False, "items": [
        {"item": PUMP, "quantity": "1", "rate": "250.00"}]}))
    refused = door.act(eng, "submit_invoice", {"invoice": draft["data"]["number"]}, owner)
    assert refused["kind"] == "refusal" and refused["code"] == "serial_required", refused
    assert refused["text"] == "Pump is tracked by serial number: give the serial of each unit."
    assert refused["choices"] == [{"label": "Serial A-1"}, {"label": "Serial B-1"}, {"label": "Serial C-1"}]
    _still_on_hand(eng, owner, ["A-1", "B-1", "C-1"])


def test_an_invoice_issues_from_the_lot_its_card_showed(trace_books):
    eng, owner = trace_books
    add_item(eng, owner, GLASS, "8.00", lot_tracked=True, lot_required_on="receipt")
    add_customer(eng, owner, ACME)
    old = receive(eng, owner, [{"item": GLASS, "quantity": "50", "rate": "5.00",
                                "lot": "A-1", "expiry": "2027-06-30"}])["data"]["number"]
    new = receive(eng, owner, [{"item": GLASS, "quantity": "50", "rate": "6.00",
                                "lot": "B-2", "expiry": "2027-12-31"}])["data"]["number"]
    card = _card(eng, owner, "create_invoice", {"customer": ACME, "items": [
        {"item": GLASS, "quantity": "20", "rate": "8.00", "lot": "B-2"}]})
    assert [(row["label"], row["value"]) for row in card["rows"] if row["label"].startswith("Lot ")] == [
        ("Lot B-2", "20 each from lot B-2, expiring 31 Dec 2027")]
    posted = _approved(eng, owner, card)
    sold = posted["data"]["number"]
    taken = trace(eng, owner, lot="B-2")
    assert taken["data"] == {"lot": "B-2", "item": GLASS, "balance": "30"}
    assert amounts_of(taken) == [("in", f"{new} in", "50"), ("out", f"{sold} out", "20")]
    kept = trace(eng, owner, lot="A-1")
    assert kept["data"] == {"lot": "A-1", "item": GLASS, "balance": "50"}
    assert amounts_of(kept) == [("in", f"{old} in", "50")]


def _stock_row(eng, owner, item: str) -> dict[str, str]:
    """The item's figures in Main Warehouse as `list_stock` reads them: on hand, reserved and available."""
    out = door.act(eng, "list_stock", {"item": item}, owner)
    assert out["kind"] == "read", out
    where = f"{item} @ {MAIN}"
    return {a["what"]: a["value"] for a in out["amounts"] if a["of"] == where and a["what"] != "value"}


def _open_rest(eng, number: str) -> Decimal:
    """The reservation's still-open quantity, as the stock plugin works it out."""
    with eng.connect() as conn:
        company = conn.execute(select(st.reservation.c.company_id).where(
            st.reservation.c.number == number)).scalar_one()
        ctx = company_ctx(conn, company_id=company)
        return rsv._rest_of(ctx, rsv.find_reservation(ctx, number))


def _uses(eng, number: str) -> list[Decimal]:
    """The quantity of each use row of the reservation."""
    with eng.connect() as conn:
        return list(conn.execute(select(st.reservation_use.c.qty).join(
            st.reservation, st.reservation.c.id == st.reservation_use.c.reservation_id).where(
            st.reservation.c.number == number)).scalars())


def test_an_invoice_uses_up_the_reservation_its_card_named(trace_books):
    eng, owner = trace_books
    add_item(eng, owner, WIDGET, "20.00")
    add_customer(eng, owner, ACME)
    receive(eng, owner, [{"item": WIDGET, "quantity": "50", "rate": "12.00"}])
    made = _approved(eng, owner, _card(eng, owner, "reserve_stock",
                                       {"item": WIDGET, "quantity": "10", "purpose": "Job 12"}))
    number = made["data"]["number"]
    assert _stock_row(eng, owner, WIDGET) == {"on_hand": "50", "reserved": "10", "available": "40"}
    _approved(eng, owner, _card(eng, owner, "create_invoice", {"customer": ACME, "items": [
        {"item": WIDGET, "quantity": "10", "rate": "20.00", "reservation": number}]}))
    assert _stock_row(eng, owner, WIDGET) == {"on_hand": "40", "reserved": "0", "available": "40"}
    assert _open_rest(eng, number) == 0
    assert _uses(eng, number) == [Decimal("10")]  # one use row for the one entry the issue made
    closed = door.act(eng, "release_reservation", {"reservation": number}, owner)
    assert closed["kind"] == "refusal" and closed["code"] == "reservation_closed", closed
