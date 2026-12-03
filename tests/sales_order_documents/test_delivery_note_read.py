"""The delivery note read through the door: one delivery in text, html and PDF, its lines in the order's line
order with each quantity a named figure, a part delivery and the rest, and the refusal for an unknown number."""
from __future__ import annotations

from order_paper_books import books, deliver, play, read, refuse, take_order  # noqa: F401


def test_delivery_note_in_text(books):
    eng, owner = books
    order = take_order(eng, owner, [("Circuit Board", "3"), ("Copper Wire", "2")], "2026-11-20")
    number = deliver(eng, owner, order)
    assert (order, number) == ("SO-2026-00001", "DN-2026-00001")
    out = read(eng, owner, "get_delivery_note_document", {"delivery": number})
    assert out["text"] == (
        "Delivery note DN-2026-00001 for SO-2026-00001: line 1 Circuit Board 3, line 2 Copper Wire 2. "
        "Delivery Note. Stark Manufacturing. Customer: Initech. "
        "DN-2026-00001, dated 15 Nov 2026, for order SO-2026-00001. "
        "Item Circuit Board; Quantity 3. Item Copper Wire; Quantity 2. Thank you, Stark Manufacturing."), out["text"]
    assert out["data"] == {
        "number": "DN-2026-00001", "order": "SO-2026-00001", "customer": "Initech", "date": "2026-11-15",
        "ship_to": None,
        "lines": [{"line": 1, "item": "Circuit Board", "quantity": "3"},
                  {"line": 2, "item": "Copper Wire", "quantity": "2"}],
        "parties": [{"label": "Customer", "name": "Initech", "email": None, "city": None, "address": None}]}
    assert [(a["what"], a["of"], a["value"], a["kind"]) for a in out["amounts"]] == [
        ("quantity", "line 1", "3", "quantity"), ("quantity", "line 2", "2", "quantity")]


def test_delivery_note_in_html_and_pdf(books):
    eng, owner = books
    play(eng, owner, "set_billing_address",
         {"customer": "Initech", "address_line1": "1 Market Street", "city": "Springfield",
          "postcode": "12345", "country": "US"})
    order = take_order(eng, owner, [("Circuit Board", "3"), ("Copper Wire", "2")], "2026-11-20")
    number = deliver(eng, owner, order)
    out = read(eng, owner, "get_delivery_note_document", {"delivery": number, "format": "html"})
    assert out["text"] == (f"Delivery note {number} for {order}, as HTML: line 1 Circuit Board 3, "
                           "line 2 Copper Wire 2."), out["text"]
    page = out["data"]["html"]
    for part in ("<h1>Delivery Note</h1>", "<p>Customer: Initech</p>",
                 f"<p>{number}, dated 15 Nov 2026, for order {order}.</p>",
                 '<tr><th>Item</th><th class="n">Quantity</th></tr>',
                 '<tr><td>Circuit Board</td><td class="n">3</td></tr>',
                 '<tr><td>Copper Wire</td><td class="n">2</td></tr>'):
        assert part in page, part
    assert "Amounts in" not in page and "Total" not in page
    assert out["data"]["parties"][0]["address"] == {
        "line1": "1 Market Street", "line2": None, "city": "Springfield", "postcode": "12345", "country": "US"}
    pdf = read(eng, owner, "get_delivery_note_document", {"delivery": number, "format": "pdf"})
    link = pdf["data"]["pdf_url"]
    assert link.endswith(f"/documents/{number}.pdf"), link
    assert pdf["text"].endswith(f"Thank you, Stark Manufacturing. PDF: {link}."), pdf["text"]


def test_part_delivery_then_the_rest(books):
    eng, owner = books
    order = take_order(eng, owner, [("Circuit Board", "3"), ("Copper Wire", "2")], "2026-11-20")
    first = deliver(eng, owner, order, [("Copper Wire", "1")])
    rest = deliver(eng, owner, order)
    out = read(eng, owner, "get_delivery_note_document", {"delivery": first})
    assert out["data"]["lines"] == [{"line": 1, "item": "Copper Wire", "quantity": "1"}]
    assert out["text"].startswith(f"Delivery note {first} for {order}: line 1 Copper Wire 1. "), out["text"]
    out = read(eng, owner, "get_delivery_note_document", {"delivery": rest})
    assert out["data"]["lines"] == [{"line": 1, "item": "Circuit Board", "quantity": "3"},
                                    {"line": 2, "item": "Copper Wire", "quantity": "1"}]


def test_unknown_delivery_refuses(books):
    eng, owner = books
    out = refuse(eng, owner, "get_delivery_note_document", {"delivery": "DN-2026-00999"})
    assert out["code"] == "delivery_unknown", out
    assert out["text"] == "No delivery note DN-2026-00999 in these books.", out
