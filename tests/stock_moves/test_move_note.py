"""The transfer note: the move's document model through the hub, and its PDF through the page route."""
import asyncio
import sys
from pathlib import Path

import pytest

from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.db import read_only
from erpclaw_core.documents import registry
from erpclaw_stock import move_note

import move_books as mb

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sales_pdf"))

from test_pdf_route import _build, _call, _people, _sign_in  # noqa: E402


def test_the_hub_resolves_a_move_to_its_note(engine):
    mb.demo_stock(engine)
    with read_only(engine) as conn:
        model = registry.resolve(company_ctx(conn), "MV-2026-00001")
    assert (model.kind, model.title, model.number, model.date.isoformat()) == (
        "stock_move", "Stock move", "MV-2026-00001", mb.TODAY)
    assert model.references == ["From: Main Warehouse", "To: Leeds", "Value at book cost: 360.00 USD"]
    assert [c.title for c in model.table.columns] == ["Item", "Lot", "Serial", "Quantity", "Unit"]
    assert model.table.rows == [{"item": "Copper Wire", "lot": "", "serial": "", "quantity": "30", "unit": "unit"}]
    assert (model.closing, model.mark, model.lines, model.money) == (False, None, None, None)


def test_an_unknown_number_or_another_kind_is_no_note(engine):
    mb.demo_stock(engine)
    with read_only(engine) as conn:
        ctx = company_ctx(conn)
        with pytest.raises(Refusal) as caught:
            registry.resolve(ctx, "MV-2026-00099")
        assert caught.value.code == "document_unknown"
        with pytest.raises(Refusal) as caught:
            move_note.move_note_model(ctx, move_note.MoveNumber(number="OS-2026-00001"))
        assert caught.value.code == "document_unknown"


def test_a_note_names_its_request_and_a_cancel(engine):
    books = mb.make_books(engine, "move note request", items={"@item:gizmo": {"method": "fifo"}},
                          receipts=[("@item:gizmo", "50", "40.00")])
    mb.play(books, {"source": "Main Warehouse", "target": "Leeds", "lines": [{"item": "Gizmo", "quantity": "10"}]},
            "request_stock")
    mb.play(books, {"request": "REQ-2026-00001", "lines": [{"item": "Gizmo", "quantity": "6"}]})
    with engine.connect() as conn:
        model = move_note.move_note_model(books.ctx(conn), move_note.MoveNumber(number="MV-2026-00001"))
    assert model["references"] == ["From: Main Warehouse", "To: Leeds", "Request: REQ-2026-00001",
                                   "Value at book cost: 240.00 USD"]
    assert model["mark"] is None
    mb.play(books, {"document": "MV-2026-00001", "date": mb.TODAY}, "cancel_stock_movement")
    with engine.connect() as conn:
        model = move_note.move_note_model(books.ctx(conn), move_note.MoveNumber(number="MV-2026-00001"))
    assert model["mark"] == "Cancelled"
    assert model["table"]["rows"] == [{"item": "Gizmo", "lot": "", "serial": "", "quantity": "6", "unit": "unit"}]


def test_the_page_route_serves_the_note_as_a_pdf(engine):
    mb.demo_stock(engine)

    async def scenario():
        owner, _, _ = _people(engine)
        built = _build(engine, owner, open_page=False)
        cookies = await _sign_in(built.app, engine, "owner")
        status, headers, _, payload = await _call(built.app, "GET", "/documents/MV-2026-00001.pdf", cookies)
        assert status == 200
        assert headers["content-type"] == "application/pdf"
        assert headers["content-disposition"] == 'inline; filename="Stock-Move-MV-2026-00001.pdf"'
        with read_only(engine) as conn:
            rendered, _ = registry.render_number(company_ctx(conn), "MV-2026-00001")
        assert payload == rendered
        status, _, _, _ = await _call(built.app, "GET", "/documents/MV-2026-00099.pdf", cookies)
        assert status == 404

    asyncio.run(scenario())
