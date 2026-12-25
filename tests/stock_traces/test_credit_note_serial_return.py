"""A credit note takes back the serial its card showed, taxed or not.

A credit note of a serial item names the serial on its card, with the cost of
taking that unit back into stock. The approval takes back that same unit: the
serial is on hand again, and the posting carries the stock legs with the
credit. A taxed credit of a lot item takes the goods back into the lot the
sale took, and crediting everything on a serial line takes its one serial back.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import door
from erpclaw_sales import tables as t
from trace_books import GLASS, MAIN, PUMP, add_customer, add_item, amounts_of, invoice, receive, serial, trace
from trace_books import trace_books as trace_books  # the shared books fixture

ACME = "Acme Corporation"


def _add_tax(eng, owner, **marks):
    fields = {"name": "VAT", "kind": "sale", "rate": "10", **marks}
    card = door.act(eng, "add_tax_rate", fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _pumps(eng, owner) -> str:
    """Pump, tracked by serial number, received one unit per line at 180.00; the receipt's number."""
    add_item(eng, owner, PUMP, "250.00", serial_tracked=True)
    add_customer(eng, owner, ACME)
    lines = [{"item": PUMP, "quantity": "1", "rate": "180.00", "first_serial": number, "serial_count": 1}
             for number in ("A-1", "B-1", "C-1")]
    return receive(eng, owner, lines)["data"]["number"]


def _card(eng, owner, action: str, fields: dict) -> dict:
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    return card


def _posted(eng, owner, card: dict) -> dict:
    out = door.approve(eng, card["card_id"], card["digest"], owner)
    assert out["kind"] == "posted", out
    return out


def _ledger_lines(posted: dict) -> list:
    return sorted((ln["account"], ln["side"], ln["amount"]) for ln in posted["ledger"][0]["lines"])


def _invoice_row(eng, number: str) -> dict:
    with eng.connect() as conn:
        return dict(conn.execute(select(t.invoice).where(
            t.invoice.c.number == number)).mappings().one())


def _sold_one_pump(eng, owner, rate: str) -> dict:
    """One pump invoiced with serial B-1 and VAT; the posted invoice."""
    return invoice(eng, owner, ACME, [{"item": PUMP, "quantity": "1", "rate": rate,
                                      "serial": "B-1", "taxes": ["VAT"]}])


@pytest.mark.parametrize("included", [False, True])
def test_a_taxed_credit_note_takes_back_the_serial_its_card_showed(trace_books, included):
    eng, owner = trace_books
    gr = _pumps(eng, owner)
    _add_tax(eng, owner, **({"price_included": True} if included else {}))
    rate = "275.00" if included else "250.00"
    sold = _sold_one_pump(eng, owner, rate)
    inv = sold["data"]["number"]
    assert sold["data"] == {"number": inv, "total": "275.00"}
    assert _ledger_lines(sold) == [
        ("1200", "debit", "275.00"), ("1300", "credit", "180.00"), ("2210", "credit", "25.00"),
        ("4100", "credit", "250.00"), ("5100", "debit", "180.00")]
    out = serial(eng, owner, serial="B-1")
    assert out["data"]["status"] == "sold", out
    card = _card(eng, owner, "create_credit_note", {
        "invoice": inv, "items": [{"item": PUMP, "quantity": "1", "serial": "B-1"}]})
    rows = {row["label"]: row["value"] for row in card["rows"]}
    assert rows["Credit"] == f"line 1: 1 x Pump @ {rate} = {rate} plus VAT 25.00"
    assert rows["Back into stock"] == f"1 into Main Warehouse against {inv} at 180.00"
    labels = [row["label"] for row in card["rows"]]
    assert labels[labels.index("Back into stock") + 1] == "Serial B-1"
    assert rows["Serial B-1"] == "1 each, serial B-1"
    assert rows["Total credit"] == "275.00 USD"
    assert rows["Outstanding after"] == "0.00 USD"
    posted = _posted(eng, owner, card)
    assert posted["data"] == {"number": "CN-2026-00001", "total": "275.00"}
    assert _ledger_lines(posted) == [
        ("1200", "credit", "275.00"), ("1300", "debit", "180.00"), ("2210", "debit", "25.00"),
        ("4100", "debit", "250.00"), ("5100", "credit", "180.00")]
    assert [ln["party"] for ln in posted["ledger"][0]["lines"] if ln["account"] == "1200"] == [ACME]
    row = _invoice_row(eng, inv)
    assert row["outstanding"] == Decimal("0.00") and row["status"] == "credited", row
    back = serial(eng, owner, serial="B-1")
    assert back["data"] == {"serial": "B-1", "item": PUMP, "status": "on_hand", "warehouse": MAIN}, back
    assert amounts_of(back) == [("in", gr, "1"), ("out", inv, "1"), ("in", "CN-2026-00001", "1")]
    for number in ("A-1", "C-1"):
        kept = serial(eng, owner, serial=number)
        assert kept["data"] == {"serial": number, "item": PUMP, "status": "on_hand",
                               "warehouse": MAIN}, kept


def test_an_untaxed_credit_note_takes_back_the_serial_its_card_showed(trace_books):
    eng, owner = trace_books
    gr = _pumps(eng, owner)
    sold = invoice(eng, owner, ACME, [{"item": PUMP, "quantity": "1", "rate": "250.00", "serial": "B-1"}])
    inv = sold["data"]["number"]
    assert sold["data"] == {"number": inv, "total": "250.00"}
    card = _card(eng, owner, "create_credit_note", {
        "invoice": inv, "items": [{"item": PUMP, "quantity": "1", "serial": "B-1"}]})
    rows = {row["label"]: row["value"] for row in card["rows"]}
    assert rows["Credit"] == "line 1: 1 x Pump @ 250.00 = 250.00"
    assert rows["Back into stock"] == f"1 into Main Warehouse against {inv} at 180.00"
    labels = [row["label"] for row in card["rows"]]
    assert labels[labels.index("Back into stock") + 1] == "Serial B-1"
    assert rows["Serial B-1"] == "1 each, serial B-1"
    assert rows["Total credit"] == "250.00 USD"
    assert rows["Outstanding after"] == "0.00 USD"
    posted = _posted(eng, owner, card)
    assert posted["data"] == {"number": "CN-2026-00001", "total": "250.00"}
    assert _ledger_lines(posted) == [
        ("1200", "credit", "250.00"), ("1300", "debit", "180.00"),
        ("4130", "debit", "250.00"), ("5100", "credit", "180.00")]
    assert [ln["party"] for ln in posted["ledger"][0]["lines"] if ln["account"] == "1200"] == [ACME]
    back = serial(eng, owner, serial="B-1")
    assert back["data"] == {"serial": "B-1", "item": PUMP, "status": "on_hand", "warehouse": MAIN}, back
    assert amounts_of(back) == [("in", gr, "1"), ("out", inv, "1"), ("in", "CN-2026-00001", "1")]


def test_a_taxed_credit_note_takes_back_into_the_lot_the_sale_took(trace_books):
    eng, owner = trace_books
    add_item(eng, owner, GLASS, "8.00", lot_tracked=True, lot_required_on="receipt")
    add_customer(eng, owner, ACME)
    _add_tax(eng, owner)
    goods = receive(eng, owner, [{"item": GLASS, "quantity": "100", "rate": "5.00",
                                 "lot": "A-77", "expiry": "2027-06-30"}])["data"]["number"]
    sold = invoice(eng, owner, ACME, [{"item": GLASS, "quantity": "30", "rate": "8.00", "taxes": ["VAT"]}])
    inv = sold["data"]["number"]
    assert sold["data"] == {"number": inv, "total": "264.00"}
    assert _ledger_lines(sold) == [
        ("1200", "debit", "264.00"), ("1300", "credit", "150.00"), ("2210", "credit", "24.00"),
        ("4100", "credit", "240.00"), ("5100", "debit", "150.00")]
    card = _card(eng, owner, "create_credit_note", {
        "invoice": inv, "items": [{"item": GLASS, "quantity": "10"}]})
    rows = {row["label"]: row["value"] for row in card["rows"]}
    assert rows["Total credit"] == "88.00 USD"
    assert rows["Outstanding after"] == "176.00 USD"
    posted = _posted(eng, owner, card)
    assert posted["data"] == {"number": "CN-2026-00001", "total": "88.00"}
    assert _ledger_lines(posted) == [
        ("1200", "credit", "88.00"), ("1300", "debit", "50.00"), ("2210", "debit", "8.00"),
        ("4100", "debit", "80.00"), ("5100", "credit", "50.00")]
    out = trace(eng, owner, lot="A-77")
    assert out["data"] == {"lot": "A-77", "item": GLASS, "balance": "80"}, out
    assert amounts_of(out) == [("in", f"{goods} in", "100"), ("out", f"{inv} out", "30"),
                               ("in", "CN-2026-00001 in", "10")]


def test_everything_on_a_serial_line_comes_back_with_its_one_serial(trace_books):
    eng, owner = trace_books
    _pumps(eng, owner)
    _add_tax(eng, owner)
    sold = _sold_one_pump(eng, owner, "250.00")
    inv = sold["data"]["number"]
    card = _card(eng, owner, "create_credit_note", {"invoice": inv, "everything": True})
    rows = {row["label"]: row["value"] for row in card["rows"]}
    assert rows["Back into stock"] == f"1 into Main Warehouse against {inv} at 180.00"
    assert rows["Serial B-1"] == "1 each, serial B-1"
    posted = _posted(eng, owner, card)
    assert posted["data"]["total"] == "275.00"
    back = serial(eng, owner, serial="B-1")
    assert back["data"]["status"] == "on_hand", back
