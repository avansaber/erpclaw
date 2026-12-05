"""Read a purchase order as a document, in text, html or a PDF link.

One model feeds the three forms: the text names the order, its lines
and its total; the html carries the same figures; the PDF link serves
the same PDF the mail stores. A mailed order reads back with the copy
mark; an order never mailed reads back without it.
"""
from __future__ import annotations

from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core import models as m

TODAY = "2026-11-15"


def _play(eng, owner, action, fields):
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _owner(eng):
    return door.person(eng)


def _stock(eng, *names) -> None:
    from erpclaw_core.common import company_ctx
    from erpclaw_core.masters import find_item, mark_stock_item

    with eng.begin() as conn:
        ctx = company_ctx(conn)
        for name in names:
            item = find_item(ctx, name)
            if item["kind"] != "stock":
                mark_stock_item(ctx, item["id"])


def _suppliers(eng, owner) -> None:
    _play(eng, owner, "add_supplier", {"name": "City Power", "email": "billing@citypower.example"})
    _play(eng, owner, "add_supplier", {"name": "Elm Bearing Foundry"})


def _order(eng, owner, **over):
    fields = {"supplier": "City Power", "delivery_date": "2026-11-20",
              "lines": [{"item": "Copper Wire", "quantity": "4"}]}
    fields.update(over)
    _, posted = _play(eng, owner, "create_purchase_order", fields)
    return posted["data"]["number"]


def _amounts(read):
    return [(a["what"], a["of"], a["value"]) for a in read["amounts"]]


def test_text_names_the_order_its_lines_and_its_total(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    owner = _owner(engine)
    _stock(engine, "Copper Wire")
    _suppliers(engine, owner)
    number = _order(engine, owner)
    read = door.act(engine, "get_purchase_order_document", {"order": number}, owner)
    assert read["kind"] == "read", read
    assert read["data"]["number"] == number
    assert read["data"]["status"] == "submitted"
    assert read["data"]["total"] == "112.00"
    assert read["data"]["copy"] is False
    assert read["data"]["lines"] == [{"line": 1, "item": "Copper Wire", "quantity": "4",
                                      "rate": "28.00", "amount": "112.00"}]
    assert ("total", None, "112.00") in _amounts(read)
    assert ("line_total", "1", "112.00") in _amounts(read)
    assert "Purchase order" in read["text"]
    assert number in read["text"]
    assert "4 x Copper Wire @ 28.00 = 112.00" in read["text"]
    assert "Supplier: City Power." in read["text"]
    assert f"{number}, dated 15 Nov 2026, delivery by 20 Nov 2026." in read["text"]
    assert "Copy" not in read["text"]


def test_html_carries_the_same_figures(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    owner = _owner(engine)
    _stock(engine, "Copper Wire")
    _suppliers(engine, owner)
    number = _order(engine, owner)
    read = door.act(engine, "get_purchase_order_document", {"order": number, "format": "html"},
                    owner)
    assert read["kind"] == "read", read
    assert read["data"]["number"] == number
    assert read["data"]["total"] == "112.00"
    assert ("total", None, "112.00") in _amounts(read)
    assert ("line_total", "1", "112.00") in _amounts(read)
    assert "Purchase order" in read["data"]["html"]
    assert number in read["data"]["html"]
    assert "112.00" in read["data"]["html"]


def test_pdf_link_serves_the_mailed_bytes(engine, monkeypatch):
    from erpclaw_core.db import metadata

    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    owner = _owner(engine)
    _stock(engine, "Copper Wire")
    _suppliers(engine, owner)
    number = _order(engine, owner)
    read = door.act(engine, "get_purchase_order_document", {"order": number, "format": "pdf"},
                    owner)
    assert read["kind"] == "read", read
    assert read["data"]["pdf_url"].endswith(f"/documents/{number}.pdf"), read["data"]
    assert read["data"]["pdf_url"] in read["text"]
    assert ("total", None, "112.00") in _amounts(read)
    table = metadata.tables["purchase_order"]
    with engine.connect() as conn:
        company = conn.execute(select(m.company.c.id)).scalar_one()
        row_id = conn.execute(select(table.c.id).where(
            table.c.company_id == company, table.c.number == number)).scalar_one()
    _play(engine, owner, "email_purchase_order", {"order": number})
    with engine.connect() as conn:
        stored = [dict(r) for r in conn.execute(select(m.file_object).where(
            m.file_object.c.voucher_type == "purchase_order",
            m.file_object.c.voucher_id == row_id)).mappings()]
    assert len(stored) == 1
    assert stored[0]["media_type"] == "application/pdf"


def test_copy_mark_follows_the_first_send(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    owner = _owner(engine)
    _stock(engine, "Copper Wire")
    _suppliers(engine, owner)
    number = _order(engine, owner)
    before = door.act(engine, "get_purchase_order_document", {"order": number}, owner)
    assert before["data"]["copy"] is False
    _play(engine, owner, "email_purchase_order", {"order": number})
    after = door.act(engine, "get_purchase_order_document", {"order": number}, owner)
    assert after["data"]["copy"] is True, after
    assert after["data"]["status"] == "sent", after
    assert "Copy" in after["text"]


def test_parties_carry_the_supplier(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    owner = _owner(engine)
    _stock(engine, "Copper Wire")
    _suppliers(engine, owner)
    number = _order(engine, owner)
    read = door.act(engine, "get_purchase_order_document", {"order": number}, owner)
    assert read["data"]["parties"][0]["label"] == "Supplier"
    assert read["data"]["parties"][0]["name"] == "City Power"
    assert read["data"]["parties"][0]["email"] == "billing@citypower.example"


def test_unknown_order_refuses(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    owner = _owner(engine)
    refused = door.act(engine, "get_purchase_order_document", {"order": "PO-2026-00009"}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "order_unknown", refused


def _cancel(eng, number):
    """Cancel the order straight on its row, so these tests do not depend
    on the cancel card."""
    from datetime import date

    from erpclaw_core.db import metadata

    with eng.begin() as conn:
        company = conn.execute(select(m.company.c.id)).scalar_one()
        table = metadata.tables["purchase_order"]
        conn.execute(table.update().where(
            table.c.company_id == company, table.c.number == number).values(
                status="cancelled", cancelled_at=date.fromisoformat(TODAY)))


def test_cancelled_order_reads_cancelled(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    owner = _owner(engine)
    _stock(engine, "Copper Wire")
    _suppliers(engine, owner)
    number = _order(engine, owner)
    _cancel(engine, number)
    read = door.act(engine, "get_purchase_order_document", {"order": number}, owner)
    assert read["data"]["status"] == "cancelled", read
    assert "Cancelled purchase order" in read["text"]


def test_tools_sit_in_their_area_and_the_document_is_declared():
    from erpclaw_core.plugins import REGISTRY, load_plugins

    load_plugins()
    manifest = REGISTRY.plugins["purchases"].manifest
    areas = {name: place.area for name, place in manifest.tool_areas.items()}
    assert areas["get_purchase_order_document"] == "purchase_orders"
    assert areas["email_purchase_order"] == "purchase_orders"
    found = [(d.kind, d.series, d.model) for d in manifest.documents]
    assert ("purchase_order", "PO", "purchase_order_model") in found
    assert "purchases.purchase_order_model" in REGISTRY.services
