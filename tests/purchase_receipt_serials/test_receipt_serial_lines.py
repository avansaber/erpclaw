"""A purchase receipt whose line carries several serials, played through the door on the demo books.

Stock writes one entry for each serial of a line, and names each answered line's own entries; the receipt pairs its
lines with stock's entries by these, so a line of three serials saves, and a plain line beside it keeps its own
entry. A partial stock answer is still refused with nothing saved. The serials put away into a bin go into it; a
cancel takes the receipt's serials out of stock, in stock's bin words where bins hold the item; a return of one
serial takes that one number out, from its bin."""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import func, select

from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_purchases.order_tables import purchase_receipt, purchase_receipt_line
from erpclaw_stock import serials
from erpclaw_stock import service as stock
from erpclaw_stock import tables as t
from erpclaw_stock.bins import bin_quantities

D = Decimal
SUPPLIER = "Elm Bearing Foundry"
PUMP = "Serial Pump"
VALVE = "Plain Valve"
WAREHOUSE = "Main Warehouse"
PARTIAL = "Nothing was saved: The stock service answered without an entry for each line, so nothing was saved."
LEAVE = "The goods leave stock outside bins; the bins keep what they hold."


def _card(engine, owner, action: str, fields: dict) -> dict:
    card = door.act(engine, action, fields, owner)
    assert card["kind"] == "card", card
    return card


def _posted(engine, owner, action: str, fields: dict) -> tuple[dict, dict]:
    card = _card(engine, owner, action, fields)
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted.get("text", posted)
    return card, posted


def _rows(card: dict, *labels: str) -> list[tuple[str, str]]:
    return [(row["label"], row["value"]) for row in card["rows"] if row["label"] in labels]


def _booked(posted: dict) -> list[tuple[str, str, str]]:
    return [(line["account"], line["side"], line["amount"]) for line in posted["ledger"][0]["lines"]]


@pytest.fixture
def books(engine):
    """The demo books with a supplier, a default warehouse, a stock item tracked by serial number and a plain one."""
    owner = door.person(engine)
    _posted(engine, owner, "add_supplier", {"name": SUPPLIER})
    _posted(engine, owner, "add_warehouse", {"name": WAREHOUSE, "default": True})
    _posted(engine, owner, "add_item", {"name": PUMP, "price": "250.00", "kind": "stock",
                                        "valuation_method": "fifo", "serial_tracked": True})
    _posted(engine, owner, "add_item", {"name": VALVE, "price": "30.00", "kind": "stock",
                                        "valuation_method": "fifo"})
    return engine, owner


def _order(engine, owner, *lines: dict) -> str:
    _, posted = _posted(engine, owner, "create_purchase_order", {
        "supplier": SUPPLIER, "delivery_date": "2026-11-20", "lines": list(lines)})
    return posted["data"]["number"]


def _ids(conn) -> tuple:
    ctx = company_ctx(conn)
    items = dict(conn.execute(select(m.item.c.name, m.item.c.id).where(m.item.c.company_id == ctx.company_id)).all())
    warehouse = conn.execute(select(t.warehouse.c.id).where(t.warehouse.c.company_id == ctx.company_id,
                                                            t.warehouse.c.name == WAREHOUSE)).scalar_one()
    return ctx, items, warehouse


def _where(engine, *numbers: str) -> dict[str, str | None]:
    """Each serial's status: on hand, or how it left; None once every entry of it was reversed."""
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        return {n: (found or {}).get("status") for n in numbers for found in [serials.status(ctx, n)]}


def _head(engine, item: str) -> tuple[Decimal, Decimal]:
    with engine.connect() as conn:
        ctx, items, warehouse = _ids(conn)
        found = stock.head(ctx, items[item], warehouse)
    return (found["qty"], found["value"]) if found else (D(0), D(0))


def _bins(engine, item: str) -> dict[str, Decimal]:
    with engine.connect() as conn:
        ctx, items, warehouse = _ids(conn)
        found = bin_quantities(ctx, items[item], warehouse)
    return {**{p["code"]: p["qty"] for p in found["bins"]}, "unassigned": found["unassigned"]["qty"]}


def _kept(engine, number: str) -> list[tuple[int, str, str | None]]:
    """Each line of the receipt with the stock entry it keeps: (line, the entry's item, the entry's serial)."""
    r, rl, e, s = purchase_receipt, purchase_receipt_line, t.entry, t.serial
    with engine.connect() as conn:
        rows = conn.execute(select(rl.c.line_no, m.item.c.name, s.c.number).join(r, r.c.id == rl.c.receipt_id).join(
            e, e.c.id == rl.c.stock_entry_id).join(m.item, m.item.c.id == e.c.item_id).outerjoin(
            s, s.c.id == e.c.serial_id).where(r.c.number == number).order_by(rl.c.line_no)).all()
    return [tuple(row) for row in rows]


def _saved(engine) -> tuple[int, int, int]:
    """How many receipts, stock entries and ledger lines the books hold."""
    with engine.connect() as conn:
        return tuple(conn.execute(select(func.count()).select_from(table)).scalar_one()
                     for table in (purchase_receipt, t.entry, m.ledger_entry))


def _cut_a_line(lines: list[dict]) -> None:
    lines[0].pop("entry_ids")


def _cut_a_unit(lines: list[dict]) -> None:
    lines[0]["entry_ids"].pop()


def test_a_line_of_three_serials_is_received_then_cancelled(books, monkeypatch):
    engine, owner = books
    order = _order(engine, owner, {"item": PUMP, "quantity": "3", "rate": "180.00"})
    fields = {"order": order, "lines": [{"item": PUMP, "received": "3", "first_serial": "P-101", "serial_count": "3"}]}

    # a partial stock answer, a line without its entries or a line of serials short of one unit's, is refused
    real = stock.receive_in
    before = _saved(engine)
    for cut in (_cut_a_line, _cut_a_unit):
        def partial(*args, cut=cut, **kwargs):
            out = real(*args, **kwargs)
            cut(out["lines"])
            return out

        with monkeypatch.context() as patched:
            patched.setattr(stock, "receive_in", partial)
            card = _card(engine, owner, "receive_purchase_order", fields)
            refused = door.approve(engine, card["card_id"], card["digest"], owner)
        assert (refused["kind"], refused["code"], refused["text"]) == ("refusal", "stale", PARTIAL)
        assert _saved(engine) == before
        assert _where(engine, "P-101", "P-102", "P-103") == {"P-101": None, "P-102": None, "P-103": None}

    card, posted = _posted(engine, owner, "receive_purchase_order", fields)
    assert _rows(card, PUMP, "Serials", "Total", "Received") == [
        (PUMP, "3 accepted at 180.00 = 540.00"), ("Serials", "3 each: P-101 to P-103"), ("Total", "540.00 USD"),
        ("Received", "3 of 3 received")]
    assert _booked(posted) == [("1300", "debit", "540.00"), ("2300", "credit", "540.00")]
    assert posted["data"]["status"] == "received"
    receipt = posted["data"]["number"]
    assert _where(engine, "P-101", "P-102", "P-103") == {"P-101": "on_hand", "P-102": "on_hand", "P-103": "on_hand"}
    assert _head(engine, PUMP) == (D(3), D("540.00"))
    assert _kept(engine, receipt) == [(1, PUMP, "P-101")]  # the line keeps its first unit's entry

    card, posted = _posted(engine, owner, "cancel_purchase_receipt", {"receipt": receipt})
    assert _rows(card, PUMP, "Total") == [(PUMP, "3 accepted: 540.00"), ("Total", "540.00 USD")]
    assert _rows(card, "Bins") == []  # the warehouse has no bins
    assert _booked(posted) == [("1300", "credit", "540.00"), ("2300", "debit", "540.00")]
    assert _where(engine, "P-101", "P-102", "P-103") == {"P-101": None, "P-102": None, "P-103": None}
    assert _head(engine, PUMP) == (D(0), D("0.00"))


def test_a_serial_line_beside_a_plain_line_into_bins_a_cancel_and_a_return_of_one_serial(books):
    engine, owner = books
    for code in ("A-01", "B-01"):
        _posted(engine, owner, "add_bin", {"warehouse": WAREHOUSE, "code": code})
    order = _order(engine, owner, {"item": PUMP, "quantity": "5", "rate": "180.00"},
                   {"item": VALVE, "quantity": "5", "rate": "20.00"})

    # the serial line first, so a plain line paired by counting would take one of its entries
    card, posted = _posted(engine, owner, "receive_purchase_order", {"order": order, "lines": [
        {"item": PUMP, "received": "3", "first_serial": "P-201", "serial_count": "3", "bin": "A-01"},
        {"item": VALVE, "received": "5", "bin": "B-01"}]})
    assert _rows(card, PUMP, "Serials", f"{PUMP} @ A-01", VALVE, f"{VALVE} @ B-01", "Total") == [
        (PUMP, "3 accepted at 180.00 = 540.00"), ("Serials", "3 each: P-201 to P-203"),
        (f"{PUMP} @ A-01", "3 put away into bin A-01, 3 each there after"),
        (VALVE, "5 accepted at 20.00 = 100.00"), (f"{VALVE} @ B-01", "5 put away into bin B-01, 5 each there after"),
        ("Total", "640.00 USD")]
    assert _booked(posted) == [("1300", "debit", "640.00"), ("2300", "credit", "640.00")]
    first = posted["data"]["number"]
    assert _kept(engine, first) == [(1, PUMP, "P-201"), (2, VALVE, None)]
    assert _bins(engine, PUMP) == {"A-01": D(3), "B-01": D(0), "unassigned": D(0)}
    assert _bins(engine, VALVE) == {"A-01": D(0), "B-01": D(5), "unassigned": D(0)}

    # a second receipt, no bin: its cancel takes its own serials out, outside the bins, in stock's bin words
    _, posted = _posted(engine, owner, "receive_purchase_order", {"order": order, "lines": [
        {"item": PUMP, "received": "2", "first_serial": "P-204", "serial_count": "2"}]})
    second = posted["data"]["number"]
    assert _kept(engine, second) == [(1, PUMP, "P-204")]
    assert _bins(engine, PUMP) == {"A-01": D(3), "B-01": D(0), "unassigned": D(2)}
    card, _ = _posted(engine, owner, "cancel_purchase_receipt", {"receipt": second})
    assert _rows(card, "Bins") == [("Bins", LEAVE)]
    assert _where(engine, "P-201", "P-202", "P-203", "P-204", "P-205") == {
        "P-201": "on_hand", "P-202": "on_hand", "P-203": "on_hand", "P-204": None, "P-205": None}
    assert _bins(engine, PUMP) == {"A-01": D(3), "B-01": D(0), "unassigned": D(0)}
    assert _head(engine, PUMP) == (D(3), D("540.00"))

    # a return of one of the three serials, from its bin
    card, posted = _posted(engine, owner, "return_to_supplier", {"receipt": first, "lines": [
        {"item": PUMP, "quantity": "1", "serial": "P-202", "bin": "A-01"}]})
    assert _rows(card, f"{PUMP} @ A-01") == [(f"{PUMP} @ A-01", "1 out of bin A-01, 2 each there after")]
    assert _booked(posted) == [("2300", "debit", "180.00"), ("1300", "credit", "180.00")]
    assert _where(engine, "P-201", "P-202", "P-203") == {"P-201": "on_hand", "P-202": "returned", "P-203": "on_hand"}
    assert _bins(engine, PUMP) == {"A-01": D(2), "B-01": D(0), "unassigned": D(0)}
    assert _head(engine, PUMP) == (D(2), D("360.00"))
    assert _head(engine, VALVE) == (D(5), D("100.00"))
