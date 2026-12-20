"""The order confirmation read through the door: one order in text, html and PDF, its figures in text order,
its discount, its bill-to address, and the refusals for an unknown order and a revision it never had.

Figures: Circuit Board at 45.00 and Copper Wire at 28.00; 2 Circuit Board are 90.00; 4 Circuit Board are 180.00,
and 10 percent off is 18.00, leaving 162.00.
"""
from __future__ import annotations

from erpclaw_books_server import areas
from erpclaw_core.common import company_ctx
from erpclaw_core.db import read_only
from erpclaw_core.documents import DocumentModel, branding, render_html
from erpclaw_core.plugins import load_plugins
from erpclaw_sales_documents import MANIFEST
from erpclaw_sales_documents import order_documents as od

from order_paper_books import books, play, read, refuse, take_order  # noqa: F401

INITECH = {"label": "Bill to", "name": "Initech", "email": "accounts@initech.example", "city": "Pune",
           "address": None}


def _amounts(out: dict) -> list[tuple]:
    return [(a["what"], a["of"], a["value"]) for a in out["amounts"]]


def test_order_in_text(books):
    eng, owner = books
    number = take_order(eng, owner, [("Circuit Board", "2")])
    out = read(eng, owner, "get_sales_order_document", {"order": number})
    assert number == "SO-2026-00001"
    assert out["text"] == (
        "Sales order SO-2026-00001, revision 1: net 90.00, discount 0.00, total 90.00 USD. "
        "Sales Order. Stark Manufacturing. Bill to: Initech. SO-2026-00001, dated 15 Nov 2026, revision 1. "
        "Deliver by 22 Nov 2026. Amounts in USD. 2 x Circuit Board @ 45.00 = 90.00. Subtotal 90.00. "
        "Total 90.00. Thank you, Stark Manufacturing."), out["text"]
    assert out["data"] == {
        "number": "SO-2026-00001", "customer": "Initech", "status": "submitted", "revision": 1,
        "date": "2026-11-15", "delivery_date": "2026-11-22", "net": "90.00", "discount": "0.00",
        "total": "90.00", "bill_to": None, "ship_to": None,
        "lines": [{"line": 1, "item": "Circuit Board", "quantity": "2", "rate": "45.00", "amount": "90.00"}],
        "parties": [INITECH]}
    assert _amounts(out) == [("net", number, "90.00"), ("discount", number, "0.00"), ("total", number, "90.00")]


def test_order_in_html_is_the_models_page(books):
    eng, owner = books
    number = take_order(eng, owner, [("Circuit Board", "2"), ("Copper Wire", "1")], "2026-11-25")
    out = read(eng, owner, "get_sales_order_document", {"order": number, "format": "html"})
    assert out["text"] == (f"Sales order {number}, revision 1, as HTML: net 118.00, discount 0.00, "
                           "total 118.00 USD."), out["text"]
    with read_only(eng) as conn:
        ctx = company_ctx(conn)
        model = DocumentModel.model_validate(od.sales_order_model_fn(ctx, od.DocumentNumber(number=number)))
        page = render_html(model, branding(ctx))
    assert out["data"]["html"] == page
    for part in ("<h1>Sales Order</h1>", "<p>Bill to: Initech</p>",
                 f"<p>{number}, dated 15 Nov 2026, revision 1.</p>", "<p>Deliver by 25 Nov 2026.</p>",
                 "<p>Subtotal 118.00.</p><p>Total 118.00.</p>"):
        assert part in page, part
    assert "Discount" not in page
    assert out["data"]["total"] == "118.00" and out["data"]["delivery_date"] == "2026-11-25"
    assert _amounts(out) == [("net", number, "118.00"), ("discount", number, "0.00"),
                             ("total", number, "118.00")]


def test_order_as_pdf_link(books):
    eng, owner = books
    number = take_order(eng, owner, [("Circuit Board", "2")])
    for fields in ({"order": number, "format": "pdf"}, {"order": number, "revision": 1, "format": "pdf"}):
        out = read(eng, owner, "get_sales_order_document", fields)
        link = out["data"]["pdf_url"]
        assert link.endswith(f"/documents/{number}.pdf"), link
        assert out["text"].startswith(f"Sales order {number}, revision 1: net 90.00"), out["text"]
        assert out["text"].endswith(f"Thank you, Stark Manufacturing. PDF: {link}."), out["text"]
        assert "html" not in out["data"]


def test_order_with_a_discount(books):
    eng, owner = books
    number = take_order(eng, owner, [("Circuit Board", "4")], discount_percent=10)
    out = read(eng, owner, "get_sales_order_document", {"order": number})
    assert (out["data"]["net"], out["data"]["discount"], out["data"]["total"]) == ("180.00", "18.00", "162.00")
    assert out["text"].startswith(f"Sales order {number}, revision 1: net 180.00, discount 18.00, "
                                  "total 162.00 USD. "), out["text"]
    assert "Subtotal 180.00. Discount 18.00. Total 162.00." in out["text"], out["text"]
    assert _amounts(out) == [("net", number, "180.00"), ("discount", number, "18.00"),
                             ("total", number, "162.00")]


def test_revision_one_of_a_changed_order_keeps_its_own_lines_and_figures(books):
    """After a change, revision 1 still reads as it was: its own lines, delivery date, discount and total."""
    eng, owner = books
    number = take_order(eng, owner, [("Circuit Board", "2")], "2026-11-22", discount_percent=10)
    play(eng, owner, "change_sales_order",
         {"order": number, "items": [{"item": "Circuit Board", "quantity": 4},
                                     {"item": "Copper Wire", "quantity": 1}],
          "delivery_date": "2026-12-01", "clear_discount": True})
    live = read(eng, owner, "get_sales_order_document", {"order": number})
    assert (live["data"]["revision"], live["data"]["delivery_date"], live["data"]["discount"],
            live["data"]["total"]) == (2, "2026-12-01", "0.00", "208.00"), live["data"]
    old = read(eng, owner, "get_sales_order_document", {"order": number, "revision": 1})
    assert old["data"] == {
        "number": "SO-2026-00001", "customer": "Initech", "status": "submitted", "revision": 1,
        "date": "2026-11-15", "delivery_date": "2026-11-22", "net": "90.00", "discount": "9.00",
        "total": "81.00", "bill_to": None, "ship_to": None,
        "lines": [{"line": 1, "item": "Circuit Board", "quantity": "2", "rate": "45.00", "amount": "90.00"}],
        "parties": [INITECH]}, old["data"]
    assert "Deliver by 22 Nov 2026." in old["text"], old["text"]
    assert "Subtotal 90.00. Discount 9.00. Total 81.00." in old["text"], old["text"]
    assert _amounts(old) == [("net", number, "90.00"), ("discount", number, "9.00"),
                             ("total", number, "81.00")]


def test_order_bill_to_is_the_billing_address(books):
    eng, owner = books
    play(eng, owner, "set_billing_address",
         {"customer": "Initech", "address_line1": "1 Market Street", "address_line2": "Suite 4",
          "city": "Springfield", "postcode": "12345", "country": "US"})
    number = take_order(eng, owner, [("Copper Wire", "2")], "2026-11-20")
    out = read(eng, owner, "get_sales_order_document", {"order": number})
    assert out["data"]["bill_to"] == "1 Market Street, Suite 4, Springfield, 12345, US", out["data"]
    assert out["data"]["ship_to"] is None
    assert out["data"]["parties"] == [{**INITECH, "address": {
        "line1": "1 Market Street", "line2": "Suite 4", "city": "Springfield", "postcode": "12345",
        "country": "US"}}]


def test_unknown_order_refuses(books):
    eng, owner = books
    out = refuse(eng, owner, "get_sales_order_document", {"order": "SO-2026-00999"})
    assert out["code"] == "order_unknown", out
    assert "SO-2026-00999" in out["text"], out


def test_revision_the_order_never_had_refuses(books):
    eng, owner = books
    number = take_order(eng, owner, [("Circuit Board", "2")])
    for form in ("text", "pdf"):
        out = refuse(eng, owner, "get_sales_order_document", {"order": number, "revision": 2, "format": form})
        assert out["code"] == "revision_unknown", out
        assert out["text"] == f"Sales order {number} has revision 1; it has no revision 2.", out


def test_the_reads_sit_in_their_declared_area():
    load_plugins()
    for contract in od.CONTRACTS:
        place = MANIFEST.tool_areas[contract.name]
        assert areas.area_of(contract.name) == place.area
        tools = next(tools for key, _, tools in areas.AREAS if key == place.area)
        assert contract.name in tools
