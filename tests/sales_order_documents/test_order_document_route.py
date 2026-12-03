"""The page route serves an order's and a delivery's PDF by number through the hub's registry, with the bytes of
the declared model service's PDF, the same bytes each time; an unknown number is 404."""
from __future__ import annotations

from erpclaw_core.common import company_ctx
from erpclaw_core.db import read_only
from erpclaw_core.documents import DocumentModel, branding, render_pdf
from erpclaw_sales_documents import MANIFEST
from erpclaw_sales_documents import order_documents as od

from order_paper_books import books, deliver, get_page, read, take_order  # noqa: F401


def _model_pdf(eng, service, number: str) -> bytes:
    with read_only(eng) as conn:
        ctx = company_ctx(conn)
        model = DocumentModel.model_validate(service(ctx, od.DocumentNumber(number=number)))
        out, _ = render_pdf(model, branding(ctx))
    return out


def test_the_documents_are_declared_on_their_series():
    declared = {doc.kind: (doc.series, doc.model) for doc in MANIFEST.documents}
    assert declared["sales_order"] == ("SO", od.SALES_ORDER_MODEL.name)
    assert declared["delivery_note"] == ("DN", od.DELIVERY_NOTE_MODEL.name)


def test_route_serves_the_order_and_the_delivery(books):
    eng, owner = books
    order = take_order(eng, owner, [("Circuit Board", "3"), ("Copper Wire", "2")], "2026-11-20")
    note = deliver(eng, owner, order)
    for number, service, name in ((order, od.sales_order_model_fn, f"Sales-Order-{order}.pdf"),
                                  (note, od.delivery_note_model_fn, f"Delivery-Note-{note}.pdf")):
        status, headers, body = get_page(eng, f"/documents/{number}.pdf")
        assert status == 200, (number, status, body[:200])
        assert headers["content-type"] == "application/pdf"
        assert headers["content-disposition"] == f'inline; filename="{name}"'
        assert body.startswith(b"%PDF-")
        assert body == _model_pdf(eng, service, number)
        assert get_page(eng, f"/documents/{number}.pdf")[2] == body


def test_route_unknown_order_and_delivery_are_404(books):
    eng, owner = books
    take_order(eng, owner, [("Circuit Board", "1")])
    for number in ("SO-2026-00999", "DN-2026-00001"):
        status, _, body = get_page(eng, f"/documents/{number}.pdf")
        assert (status, body) == (404, b"Not found"), number


def test_the_read_links_the_route(books):
    eng, owner = books
    order = take_order(eng, owner, [("Circuit Board", "1")])
    link = read(eng, owner, "get_sales_order_document", {"order": order, "format": "pdf"})["data"]["pdf_url"]
    path = link[link.index("/documents/"):]
    status, _, body = get_page(eng, path)
    assert status == 200 and body == _model_pdf(eng, od.sales_order_model_fn, order)
