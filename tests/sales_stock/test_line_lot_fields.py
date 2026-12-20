"""A sales line names its lot, serial, expired-lot tick and reservation.

A lot on a credit-note line is refused before anything is written, as not in
ERPClaw yet; a lot on an invoice or delivery line is read by stock, so on an
item not tracked by lot it is refused `lot_not_tracked`, and the tick on such
an item makes the card as before; a serial on an invoice, delivery or
credit-note line is read by stock, so on an item not tracked by serial number
it is refused `serial_not_tracked`; a reservation on an invoice or delivery
line is read by stock, so one no reservation holds is refused
`reservation_unknown`; a field on a service line, and a field on a draft
invoice, is refused by sales itself; and a line with no field works, and
posts, as before.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from erpclaw_core import approvals
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, new_id
from erpclaw_core.plugins import REGISTRY, load_plugins
from erpclaw_sales import tables as sales_t
from erpclaw_stock import tables as st

from sales_books import Books
from conftest import file_books


D = Decimal

LOT_WORDS = "The lot or batch number the owner named for this line; leave out when none was named."
SERIAL_WORDS = "The serial number the owner named for this line; leave out when none was named."
TICK_WORDS = "true only when the owner says to sell from a lot past its expiry date."
RESERVATION_WORDS = "The stock reservation number this line uses, only when the owner named one."
CREDIT_LOT_WORDS = "The lot the goods come back into, only when the owner named one."
CREDIT_SERIAL_WORDS = "The serial number that comes back, only when the owner named one."
DRAFT_WORDS = ("A draft invoice cannot keep a lot, a serial number, the expired-lot tick or a reservation. "
               "Send the invoice submitted, or leave the field out.")

NOT_TRACKED_WORDS = "Copper Wire is not tracked by lot, so it takes no lot number (B-12)."
SERIAL_NOT_TRACKED_WORDS = "Copper Wire is not tracked by serial number, so it takes none (S-1)."
CREDIT_LOT_REFUSAL = "Lot numbers on customer returns are not in ERPClaw yet."


@pytest.fixture
def stocked(engine):
    """Copper Wire kept in Main, ten on hand at 20.00; Consulting beside it, a service."""
    engine = file_books(engine)
    b = Books(engine, "Lot Fields Co")
    b.warehouse("Main", b.stock_account("1131", "Raw Materials"), default=True)
    b.customer("Acme Corporation")
    b.item("Copper Wire", "28.00")
    b.receive("Copper Wire", "Main", "10", "20.00", date(2026, 1, 1))
    with engine.begin() as conn:
        b.ids["Consulting"] = new_id()
        conn.execute(m.item.insert().values(id=b.ids["Consulting"], company_id=b.company, name="Consulting",
                                            unit="hour", standard_rate="150.00"))
    return b


def _state(b: Books) -> tuple:
    """Every row a refused card must not write, and the stock it must not move."""
    with b.engine.connect() as conn:
        counts = tuple(conn.execute(select(func.count()).select_from(tbl).where(
            tbl.c.company_id == b.company)).scalar() for tbl in
            (sales_t.invoice, sales_t.order, sales_t.delivery, sales_t.credit_note, st.entry, m.approval))
    return (*counts, b.head("Copper Wire", "Main"))


def _refused(b: Books, contract: str, args: dict) -> Refusal:
    """Propose the card, refused, with the books exactly as they were."""
    before = _state(b)
    with pytest.raises(Refusal) as caught:
        approvals.propose(b.engine, REGISTRY.contracts[contract], args, company_id=b.company)
    assert _state(b) == before
    return caught.value


def _order(b: Books, item: str = "Copper Wire", quantity: int = 2) -> str:
    _, out = b.run("create_sales_order", customer="Acme Corporation",
                   items=[{"item": item, "quantity": quantity}], delivery_date="2026-11-30")
    assert out.status == "committed", out.text
    return out.data["number"]


def _invoice(b: Books, items: list) -> str:
    _, out = b.run("create_invoice", customer="Acme Corporation", items=items)
    assert out.status == "committed", out.text
    return out.data["number"]


# ---------------------------------------------------------------- an invoice line's fields

@pytest.mark.parametrize("warehouse", [None, "Main"])
def test_an_invoice_line_unknown_reservation_is_refused_and_writes_nothing(stocked, warehouse):
    line = {"item": "Copper Wire", "quantity": 2, "reservation": "R-7"}
    if warehouse is not None:
        line["warehouse"] = warehouse
    refused = _refused(stocked, "create_invoice", {"customer": "Acme Corporation", "items": [line]})
    assert refused.code == "reservation_unknown"
    assert refused.message == "I can't find a reservation called 'R-7'."
    assert refused.data == {}  # the issue refuses


@pytest.mark.parametrize("warehouse", [None, "Main"])
def test_an_invoice_line_serial_on_an_item_without_serials_is_refused_and_writes_nothing(stocked, warehouse):
    line = {"item": "Copper Wire", "quantity": 2, "serial": "S-1"}
    if warehouse is not None:
        line["warehouse"] = warehouse
    refused = _refused(stocked, "create_invoice", {"customer": "Acme Corporation", "items": [line]})
    assert refused.code == "serial_not_tracked"
    assert refused.message == SERIAL_NOT_TRACKED_WORDS
    assert refused.data == {"item": "Copper Wire", "serial": "S-1"}


@pytest.mark.parametrize("warehouse", [None, "Main"])
def test_an_invoice_line_lot_on_an_item_without_lots_is_refused_and_writes_nothing(stocked, warehouse):
    line = {"item": "Copper Wire", "quantity": 2, "lot": "B-12"}
    if warehouse is not None:
        line["warehouse"] = warehouse
    refused = _refused(stocked, "create_invoice", {"customer": "Acme Corporation", "items": [line]})
    assert refused.code == "lot_not_tracked"
    assert refused.message == NOT_TRACKED_WORDS
    assert refused.data == {"item": "Copper Wire", "lot": "B-12"}


@pytest.mark.parametrize("warehouse", [None, "Main"])
def test_an_invoice_line_tick_on_an_item_without_lots_makes_the_card(stocked, warehouse):
    line = {"item": "Copper Wire", "quantity": 2, "use_expired_lot": True}
    if warehouse is not None:
        line["warehouse"] = warehouse
    card, out = stocked.run("create_invoice", customer="Acme Corporation", items=[line])
    assert card.status == "card", card.text
    assert [label for label, _ in card.card["lines"]] == [
        "Company", "Customer", "Item", "From", "Cost", "Total", "Date", "Due", "Tax"]
    assert out.status == "committed", out.text
    assert stocked.head("Copper Wire", "Main") == (D("8"), D("160.00"))
    stocked.verify()


# ---------------------------------------------------------------- a delivery line's fields

@pytest.mark.parametrize("warehouse", [None, "Main"])
def test_a_delivery_line_unknown_reservation_is_refused_and_writes_nothing(stocked, warehouse):
    order = _order(stocked)
    line = {"item": "Copper Wire", "quantity": 2, "reservation": "R-7"}
    if warehouse is not None:
        line["warehouse"] = warehouse
    refused = _refused(stocked, "deliver_order", {"order": order, "items": [line]})
    assert refused.code == "reservation_unknown"
    assert refused.message == "I can't find a reservation called 'R-7'."
    assert refused.data == {}  # the issue refuses


@pytest.mark.parametrize("warehouse", [None, "Main"])
def test_a_delivery_line_serial_on_an_item_without_serials_is_refused_and_writes_nothing(stocked, warehouse):
    order = _order(stocked)
    line = {"item": "Copper Wire", "quantity": 2, "serial": "S-1"}
    if warehouse is not None:
        line["warehouse"] = warehouse
    refused = _refused(stocked, "deliver_order", {"order": order, "items": [line]})
    assert refused.code == "serial_not_tracked"
    assert refused.message == SERIAL_NOT_TRACKED_WORDS
    assert refused.data == {"item": "Copper Wire", "serial": "S-1"}


@pytest.mark.parametrize("warehouse", [None, "Main"])
def test_a_delivery_line_lot_on_an_item_without_lots_is_refused_and_writes_nothing(stocked, warehouse):
    order = _order(stocked)
    line = {"item": "Copper Wire", "quantity": 2, "lot": "B-12"}
    if warehouse is not None:
        line["warehouse"] = warehouse
    refused = _refused(stocked, "deliver_order", {"order": order, "items": [line]})
    assert refused.code == "lot_not_tracked"
    assert refused.message == NOT_TRACKED_WORDS
    assert refused.data == {"item": "Copper Wire", "lot": "B-12"}


@pytest.mark.parametrize("warehouse", [None, "Main"])
def test_a_delivery_line_tick_on_an_item_without_lots_makes_the_card(stocked, warehouse):
    order = _order(stocked)
    line = {"item": "Copper Wire", "quantity": 2, "use_expired_lot": True}
    if warehouse is not None:
        line["warehouse"] = warehouse
    card, out = stocked.run("deliver_order", order=order, items=[line])
    assert card.status == "card", card.text
    assert out.status == "committed", out.text
    assert stocked.head("Copper Wire", "Main") == (D("8"), D("160.00"))
    stocked.verify()


# ---------------------------------------------------------------- a credit-note line's fields

def test_a_credit_note_line_serial_on_an_item_without_serials_is_refused_and_writes_nothing(stocked):
    number = _invoice(stocked, [{"item": "Copper Wire", "quantity": 2}])
    refused = _refused(stocked, "create_credit_note",
                       {"invoice": number, "items": [{"item": "Copper Wire", "quantity": 1, "serial": "S-1"}]})
    assert refused.code == "serial_not_tracked"
    assert refused.message == SERIAL_NOT_TRACKED_WORDS
    assert refused.data == {"item": "Copper Wire", "serial": "S-1"}  # the return refuses


def test_a_credit_note_line_lot_is_refused_and_writes_nothing(stocked):
    number = _invoice(stocked, [{"item": "Copper Wire", "quantity": 2}])
    refused = _refused(stocked, "create_credit_note",
                       {"invoice": number, "items": [{"item": "Copper Wire", "quantity": 1, "lot": "B-12"}]})
    assert refused.code == "stock_field_unsupported"
    assert refused.message == CREDIT_LOT_REFUSAL
    assert refused.data == {"field": "lot"}  # the return refuses


# ---------------------------------------------------------------- a field where no stock moves

def test_a_field_on_a_service_invoice_line_is_refused_with_its_field(stocked):
    refused = _refused(stocked, "create_invoice",
                       {"customer": "Acme Corporation",
                        "items": [{"item": "Copper Wire", "quantity": 1},
                                  {"item": "Consulting", "quantity": 1, "lot": "B-12"}]})
    assert refused.code == "item_not_stock"
    assert refused.data == {"field": "items.1.lot"}
    assert refused.message == "Consulting is not a stock item: its line cannot carry a lot number."


def test_a_tick_on_a_service_invoice_line_is_refused_with_its_field(stocked):
    refused = _refused(stocked, "create_invoice",
                       {"customer": "Acme Corporation",
                        "items": [{"item": "Consulting", "quantity": 1, "use_expired_lot": True}]})
    assert refused.code == "item_not_stock"
    assert refused.data == {"field": "items.0.use_expired_lot"}
    assert refused.message == "Consulting is not a stock item: its line cannot carry the expired-lot tick."


def test_a_field_on_a_service_delivery_line_is_refused_with_its_field(stocked):
    order = _order(stocked, item="Consulting", quantity=3)
    refused = _refused(stocked, "deliver_order",
                       {"order": order, "items": [{"item": "Consulting", "quantity": 2, "reservation": "R-7"}]})
    assert refused.code == "item_not_stock"
    assert refused.data == {"field": "items.0.reservation"}
    assert refused.message == "Consulting is not a stock item: its line cannot carry a reservation."


def test_a_field_on_a_service_credit_line_is_refused_with_its_field(stocked):
    number = _invoice(stocked, [{"item": "Consulting", "quantity": 2}])
    refused = _refused(stocked, "create_credit_note",
                       {"invoice": number, "items": [{"item": "Consulting", "quantity": 1, "serial": "S-1"}]})
    assert refused.code == "item_not_stock"
    assert refused.data == {"field": "items.0.serial"}
    assert refused.message == f"Line 1 of {number} was not sold from stock: it cannot carry a serial number."


def test_a_service_line_field_wins_over_a_stock_line_field(stocked):
    """Sales rules run before any stock call: the service line's field is refused, not the stock line's."""
    refused = _refused(stocked, "create_invoice",
                       {"customer": "Acme Corporation",
                        "items": [{"item": "Copper Wire", "quantity": 1, "lot": "B-12"},
                                  {"item": "Consulting", "quantity": 1, "lot": "B-12"}]})
    assert (refused.code, refused.data) == ("item_not_stock", {"field": "items.1.lot"})


# ---------------------------------------------------------------- a draft keeps no field

@pytest.mark.parametrize("field, value", [("lot", "B-12"), ("serial", "S-1"), ("use_expired_lot", True),
                                          ("reservation", "R-7")])
def test_a_draft_invoice_with_a_field_is_refused(stocked, field, value):
    refused = _refused(stocked, "create_invoice",
                       {"customer": "Acme Corporation", "submit": False,
                        "items": [{"item": "Copper Wire", "quantity": 2, field: value}]})
    assert refused.code == "stock_fields_draft"
    assert refused.message == DRAFT_WORDS


def test_a_draft_invoice_without_a_field_is_made_as_before(stocked):
    card, _ = stocked.run("create_invoice", customer="Acme Corporation", submit=False,
                          items=[{"item": "Copper Wire", "quantity": 2}])
    assert card.status == "card", card.text
    assert card.card["title"] == "Save a draft sales invoice"


@pytest.mark.parametrize("field, value", [("lot", ""), ("serial", ""), ("reservation", ""),
                                          ("use_expired_lot", False)])
def test_an_unset_field_is_no_field(stocked, field, value):
    """A text sent empty, and the tick sent false, count as none named: the draft is made."""
    card, _ = stocked.run("create_invoice", customer="Acme Corporation", submit=False,
                          items=[{"item": "Copper Wire", "quantity": 2, field: value}])
    assert card.status == "card", card.text


# ---------------------------------------------------------------- the offered schemas

def _line(action: str) -> dict:
    load_plugins()
    items = REGISTRY.contracts[action].tool_schema()["function"]["parameters"]["properties"]["items"]
    return items.get("items", items)["properties"]


def test_the_invoice_line_schema_carries_the_four_fields_with_their_words():
    line = _line("create_invoice")
    assert line["lot"]["description"] == LOT_WORDS
    assert line["serial"]["description"] == SERIAL_WORDS
    assert line["use_expired_lot"]["description"] == TICK_WORDS
    assert line["reservation"]["description"] == RESERVATION_WORDS
    assert line["lot"]["type"] == "string" and line["serial"]["type"] == "string"
    assert line["use_expired_lot"]["type"] == "boolean" and line["use_expired_lot"]["default"] is False
    assert line["reservation"]["type"] == "string"


def test_the_delivery_line_schema_carries_the_four_fields_with_their_words():
    line = _line("deliver_order")
    assert line["lot"]["description"] == LOT_WORDS
    assert line["serial"]["description"] == SERIAL_WORDS
    assert line["use_expired_lot"]["description"] == TICK_WORDS
    assert line["reservation"]["description"] == RESERVATION_WORDS


def test_the_credit_note_line_schema_carries_lot_and_serial_only():
    line = _line("create_credit_note")
    assert line["lot"]["description"] == CREDIT_LOT_WORDS
    assert line["serial"]["description"] == CREDIT_SERIAL_WORDS
    assert "use_expired_lot" not in line and "reservation" not in line


def test_a_sales_order_line_carries_no_field():
    """Orders take InvoiceItem, unchanged: the fields start at the invoice, the delivery and the credit note."""
    line = _line("create_sales_order")
    assert "lot" not in line and "serial" not in line
    assert "use_expired_lot" not in line and "reservation" not in line


# ---------------------------------------------------------------- a line with no field

def _invoice_id(b: Books, number: str) -> str:
    with b.engine.connect() as conn:
        return conn.execute(select(sales_t.invoice.c.id).where(sales_t.invoice.c.company_id == b.company,
                                                              sales_t.invoice.c.number == number)).scalar_one()


def test_a_line_with_no_field_makes_the_same_card_and_posting(stocked):
    _, out = stocked.run("create_invoice", customer="Acme Corporation",
                         items=[{"item": "Copper Wire", "quantity": 2}])
    assert out.status == "committed", out.text
    card, _ = stocked.run("create_invoice", customer="Acme Corporation",
                          items=[{"item": "Copper Wire", "quantity": 1}])
    assert card.status == "card", card.text
    rows = {}
    for i, (label, value) in enumerate(card.card["lines"]):
        rows[label] = (value, [a["value"] for a in card.card["amounts"]
                               if a["where"] == "lines" and a["index"] == i])
    assert [label for label, _ in card.card["lines"]] == [
        "Company", "Customer", "Item", "From", "Cost", "Total", "Date", "Due", "Tax"]
    assert rows["Item"][0] == "1 x Copper Wire @ 28.00 = 28.00"
    assert rows["From"][0] == "Main (8 on hand)"
    assert rows["Cost"] == ("Cost of goods sold 20.00 USD", ["20.00"])
    assert rows["Total"] == ("28.00 USD", ["28.00"])
    assert stocked.posting("sales_invoice", _invoice_id(stocked, out.data["number"])) == sorted([
        ("1131", None, D("0.00"), D("40.00")), ("1200", "Acme Corporation", D("56.00"), D("0.00")),
        ("4100", None, D("0.00"), D("56.00")), ("5100", None, D("40.00"), D("0.00"))])
    stocked.verify()


def test_a_delivery_and_credit_with_no_field_post_as_before(stocked):
    order = _order(stocked)
    _, delivered = stocked.run("deliver_order", order=order)
    assert delivered.status == "committed", delivered.text
    with stocked.engine.connect() as conn:
        did = conn.execute(select(sales_t.delivery.c.id).where(sales_t.delivery.c.company_id == stocked.company,
                                                               sales_t.delivery.c.number ==
                                                               delivered.data["number"])).scalar_one()
    assert stocked.posting("sales_delivery", did) == sorted([
        ("1131", None, D("0.00"), D("40.00")), ("5100", None, D("40.00"), D("0.00"))])
    number = _invoice(stocked, [{"item": "Copper Wire", "quantity": 2}])
    _, credited = stocked.run("create_credit_note", invoice=number,
                              items=[{"item": "Copper Wire", "quantity": 2}])
    assert credited.status == "committed", credited.text
    with stocked.engine.connect() as conn:
        cid = conn.execute(select(sales_t.credit_note.c.id).where(
            sales_t.credit_note.c.company_id == stocked.company,
            sales_t.credit_note.c.number == credited.data["number"])).scalar_one()
    assert stocked.posting("sales_credit_note", cid) == sorted([
        ("1131", None, D("40.00"), D("0.00")), ("1200", "Acme Corporation", D("0.00"), D("56.00")),
        ("4130", None, D("56.00"), D("0.00")), ("5100", None, D("0.00"), D("40.00"))])
    assert stocked.head("Copper Wire", "Main") == (D("8"), D("160.00"))
    stocked.verify()
