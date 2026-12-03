"""The order and delivery models on rows as read, with no books: an older revision's header and lines, a
cancelled order's mark, the ship-to party next to the bill-to, the address as one text, the revision checks, and
the same model giving the same bytes."""
from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest

from erpclaw_core.common import Refusal
from erpclaw_core.documents import branding_from_dict, render_pdf, render_text
from erpclaw_sales_documents import order_documents as od

D = Decimal
MARKET = {"address_line1": "1 Market Street", "address_line2": None, "city": "Springfield",
          "postcode": "12345", "country": "US"}
WAREHOUSE = {"address_line1": "9 Warehouse Avenue", "address_line2": None, "city": "Shelbyville",
             "postcode": "54321", "country": "US"}
BRAND = branding_from_dict("Stark Manufacturing", {})


def _order(**changes) -> dict:
    """Revision 1 of an order as `order_data` reads it: 2 Circuit Board at 45.00, no discount."""
    data = {"number": "SO-2026-00001", "status": "submitted", "revision": 1,
            "posting_date": dt.date(2026, 11, 15), "delivery_date": dt.date(2026, 11, 22), "currency": "USD",
            "customer": {"name": "Hooli", "email": "payables@hooli.example", "city": "Mountain View"},
            "billing": MARKET, "ship_to": None,
            "lines": [{"line": 1, "item": "Circuit Board", "unit": "unit", "quantity": D("2"), "rate": D("45.00"),
                       "amount": D("90.00")}],
            "net": D("90.00"), "discount": None, "total": D("90.00")}
    return {**data, **changes}


def _delivery(**changes) -> dict:
    data = {"number": "DN-2026-00001", "posting_date": dt.date(2026, 11, 15), "order": "SO-2026-00001",
            "currency": "USD", "customer": {"name": "Initech", "email": None, "city": None}, "billing": None,
            "ship_to": None, "lines": [{"line": 1, "item": "Circuit Board", "quantity": "3"},
                                       {"line": 2, "item": "Copper Wire", "quantity": "2"}]}
    return {**data, **changes}


def test_address_as_one_text():
    assert od.address_text(MARKET) == "1 Market Street, Springfield, 12345, US"
    assert od.address_text({**MARKET, "address_line2": "Suite 4"}) == "1 Market Street, Suite 4, Springfield, 12345, US"
    assert od.address_text({**MARKET, "postcode": None}) == "1 Market Street, Springfield, US"
    assert od.address_text(None) is None


def test_an_older_revision_shows_its_own_header_and_lines():
    old = od.order_document_model(_order())
    assert old.references == ["SO-2026-00001, dated 15 Nov 2026, revision 1.", "Deliver by 22 Nov 2026."]
    assert [(ln.item, ln.quantity, ln.amount) for ln in old.lines] == [("Circuit Board", "2", "90.00")]
    assert (old.money.subtotal, old.money.discount, old.money.total) == ("90.00", None, "90.00")
    live = od.order_document_model(_order(
        revision=2, delivery_date=dt.date(2026, 11, 25),
        lines=[*_order()["lines"], {"line": 2, "item": "Copper Wire", "unit": "unit", "quantity": D("1"),
                                    "rate": D("28.00"), "amount": D("28.00")}],
        net=D("118.00"), total=D("118.00")))
    assert live.references == ["SO-2026-00001, dated 15 Nov 2026, revision 2.", "Deliver by 25 Nov 2026."]
    assert render_text(live, BRAND) == (
        "Sales Order. Stark Manufacturing. Bill to: Hooli. SO-2026-00001, dated 15 Nov 2026, revision 2. "
        "Deliver by 25 Nov 2026. Amounts in USD. 2 x Circuit Board @ 45.00 = 90.00. "
        "1 x Copper Wire @ 28.00 = 28.00. Subtotal 118.00. Total 118.00. Thank you, Stark Manufacturing.")


def test_the_model_blocks():
    model = od.order_document_model(_order(discount=D("18.00"), net=D("180.00"), total=D("162.00")))
    assert (model.kind, model.template, model.title, model.file_word) == (
        "sales_order", "sales-order-pdf/1", "Sales Order", "Sales-Order")
    assert model.currency_line is True and model.mark is None and model.table is None
    money = model.money
    assert (money.subtotal, money.discount, money.total, money.taxes, money.paid, money.due) == (
        "180.00", "18.00", "162.00", [], None, None)


def test_a_cancelled_order_is_marked():
    model = od.order_document_model(_order(status="cancelled"))
    assert model.mark == "Cancelled"
    assert render_text(model, BRAND).startswith("Sales Order. Cancelled. Stark Manufacturing. ")


def test_bill_to_and_ship_to_parties():
    model = od.order_document_model(_order(ship_to=WAREHOUSE))
    assert [(p.label, p.name) for p in model.parties] == [("Bill to", "Hooli"), ("Ship to", "Hooli")]
    bill, ship = model.parties
    assert (bill.email, bill.city, bill.address.line1, bill.address.city) == (
        "payables@hooli.example", "Mountain View", "1 Market Street", "Springfield")
    assert (ship.email, ship.city, ship.address.line1, ship.address.city, ship.address.postcode) == (
        None, None, "9 Warehouse Avenue", "Shelbyville", "54321")
    alone = od.order_document_model(_order())
    assert [p.label for p in alone.parties] == ["Bill to"]


def test_the_delivery_note_model():
    model = od.delivery_document_model(_delivery(ship_to=WAREHOUSE))
    assert (model.kind, model.template, model.title, model.file_word) == (
        "delivery_note", "delivery-note-pdf/1", "Delivery Note", "Delivery-Note")
    assert model.money is None and model.lines is None and model.currency_line is False
    assert [(c.key, c.title, c.width, c.align) for c in model.table.columns] == [
        ("item", "Item", 7, "left"), ("quantity", "Quantity", 2, "right")]
    assert model.table.rows == [{"item": "Circuit Board", "quantity": "3"},
                                {"item": "Copper Wire", "quantity": "2"}]
    assert model.references == ["DN-2026-00001, dated 15 Nov 2026, for order SO-2026-00001."]
    assert [(p.label, p.address.line1 if p.address else None) for p in model.parties] == [
        ("Customer", None), ("Ship to", "9 Warehouse Avenue")]
    assert [p.label for p in od.delivery_document_model(_delivery()).parties] == ["Customer"]


def test_revision_checks():
    order = {"number": "SO-2026-00001", "revision": 2}
    assert od.checked_revision(order, [1, 2], 1, "text") == 1
    assert od.checked_revision(order, [1, 2], 1, "html") == 1
    assert od.checked_revision(order, [1, 2], 2, "pdf") == 2
    with pytest.raises(Refusal) as refused:
        od.checked_revision(order, [1, 2], 1, "pdf")
    assert refused.value.code == "revision_pdf"
    assert str(refused.value) == ("The PDF shows SO-2026-00001 as it is now, revision 2. "
                                  "Ask for text or html for revision 1.")
    for asked, form in ((3, "text"), (3, "pdf"), (0, "html")):
        with pytest.raises(Refusal) as refused:
            od.checked_revision(order, [1, 2], asked, form)
        assert refused.value.code == "revision_unknown"
        assert str(refused.value) == f"Sales order SO-2026-00001 has revisions 1, 2; it has no revision {asked}."


def test_the_same_model_gives_the_same_bytes():
    for model in (od.order_document_model(_order(ship_to=WAREHOUSE)), od.delivery_document_model(_delivery())):
        first, _ = render_pdf(model, BRAND)
        second, _ = render_pdf(model, BRAND)
        assert first.startswith(b"%PDF-") and first == second
