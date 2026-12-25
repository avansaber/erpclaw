"""The invoice read: an invoice made from an order names that order in one more reference line, in text, html
and the PDF's model; an invoice not made from an order reads as the renderers give it with no order. The read's
data carries the due date: posting date 15 Nov 2026 plus 30 days is 15 Dec 2026; plus 14 days is 29 Nov 2026; a
credit note has none."""
from __future__ import annotations

from erpclaw_core.common import company_ctx
from erpclaw_core.db import read_only
from erpclaw_sales_documents import document_models, documents

from order_paper_books import books, deliver, play, read, take_order  # noqa: F401


def _invoice_from_order(eng, owner, customer: str = "Initech") -> tuple[str, str]:
    order = take_order(eng, owner, [("Copper Wire", "2")], "2026-11-20", customer=customer)
    deliver(eng, owner, order)
    posted = play(eng, owner, "create_invoice", {"customer": customer, "order": order})
    return order, posted["data"]["number"]


def _plain_invoice(eng, owner, customer: str = "Hooli") -> str:
    posted = play(eng, owner, "create_invoice", {"customer": customer, "items": [{"item": "Copper Wire",
                                                                                  "quantity": "1"}]})
    return posted["data"]["number"]


def _model(eng, number: str) -> dict:
    with read_only(eng) as conn:
        return document_models.invoice_model_fn(company_ctx(conn), document_models.DocumentNumber(number=number))


def test_invoice_from_an_order_names_the_order(books):
    eng, owner = books
    order, number = _invoice_from_order(eng, owner)
    out = read(eng, owner, "get_invoice_document", {"invoice": number})
    assert (f"Bill to: Initech. {number}, dated 15 Nov 2026, due 15 Dec 2026. Order {order}. "
            "Amounts in USD. 2 x Copper Wire @ 28.00 = 56.00.") in out["text"], out["text"]
    html = read(eng, owner, "get_invoice_document", {"invoice": number, "format": "html"})["data"]["html"]
    assert f"<p>{number}, dated 15 Nov 2026, due 15 Dec 2026.</p><p>Order {order}.</p><p>Amounts in USD.</p>" in html
    assert _model(eng, number)["references"] == [f"{number}, dated 15 Nov 2026, due 15 Dec 2026.",
                                                 f"Order {order}."]


def test_invoice_not_from_an_order_is_as_the_renderers_give_it(books):
    eng, owner = books
    number = _plain_invoice(eng, owner)
    out = read(eng, owner, "get_invoice_document", {"invoice": number})
    html = read(eng, owner, "get_invoice_document", {"invoice": number, "format": "html"})["data"]["html"]
    with read_only(eng) as conn:
        stored = documents.get_invoice_model(company_ctx(conn), number)
    assert stored["order"] is None
    params = {key: stored[key] for key in documents._INVOICE_KEYS}
    assert out["text"] == documents.render_invoice(**params)
    assert html == documents.render_invoice_html(**params)
    assert "Order " not in out["text"]
    assert _model(eng, number)["references"] == [f"{number}, dated 15 Nov 2026, due 15 Dec 2026."]


def test_the_read_carries_the_due_date(books):
    eng, owner = books
    number = _plain_invoice(eng, owner)
    for form in ("text", "html", "pdf"):
        out = read(eng, owner, "get_invoice_document", {"invoice": number, "format": form})
        assert out["data"]["due_date"] == "2026-12-15", (form, out["data"])


def test_the_due_date_follows_the_customers_payment_days(books):
    eng, owner = books
    play(eng, owner, "change_customer", {"customer": "Initech", "payment_days": 14})
    _, number = _invoice_from_order(eng, owner)
    out = read(eng, owner, "get_invoice_document", {"invoice": number})
    assert out["data"]["due_date"] == "2026-11-29", out["data"]
    assert [(a["what"], a["value"]) for a in out["amounts"]] == [("total", "56.00"), ("paid", "0.00"), ("outstanding", "56.00")]


def test_a_credit_note_has_no_due_date(books):
    eng, owner = books
    number = _plain_invoice(eng, owner)
    credited = play(eng, owner, "create_credit_note", {"invoice": number, "everything": True})
    out = read(eng, owner, "get_invoice_document", {"invoice": credited["data"]["number"]})
    assert out["data"]["due_date"] is None, out["data"]
