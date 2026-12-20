"""The hub's page route serves the pick list by its number and the packing slip by a package number, at the hub's PDF
link, with the bytes the hub renders; an unknown number, or either document while the warehouse plugin is off, gets
404."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from urllib.parse import urlsplit

from erpclaw_core import door
from erpclaw_core.common import company_ctx
from erpclaw_core.db import read_only
from erpclaw_core.documents import pdf_url, registry
from erpclaw_core.plugins import disable_plugin
import pytest

TESTS = Path(__file__).resolve().parents[1]
for folder in ("sales_pdf", "sales_order_documents", "stock_moves"):
    sys.path.insert(0, str(TESTS / folder))

import move_books as mb  # noqa: E402
from order_paper_books import play  # noqa: E402
from test_pdf_route import _build, _call, _people, _sign_in  # noqa: E402

SERVED = (("PK-2026-00001", "Pick-List-PK-2026-00001.pdf"), ("PKG-2026-00001", "Packing-Slip-PKG-2026-00001.pdf"),
          ("PKG-2026-00002", "Packing-Slip-PKG-2026-00002.pdf"))


def packed_twice(engine) -> None:
    """The demo books, one company as the page route serves, with 70 Copper Wire in Main Warehouse: an order of 30,
    its pick list confirmed, and the wire packed into a closed box (20) and an envelope (10), each by card."""
    mb.demo_stock(engine)
    owner = door.person(engine)
    order = play(engine, owner, "create_sales_order", {
        "customer": "Initech", "delivery_date": "2026-11-20", "items": [{"item": "Copper Wire", "quantity": "30"}]})
    number = play(engine, owner, "make_pick_list", {"order": order["data"]["number"]})["data"]["number"]
    play(engine, owner, "confirm_pick", {"pick": number})
    for quantity, fields in (("20", {"close": True}), ("10", {"kind": "envelope"})):
        play(engine, owner, "pack_pick", {"pick": number, "lines": [{"item": "Copper Wire", "quantity": quantity}],
                                          **fields})


def _path(number: str) -> str:
    path = urlsplit(pdf_url(number)).path
    assert path == f"/documents/{number}.pdf"
    return path


def test_the_page_route_serves_the_pick_list_and_the_packing_slip(engine):
    packed_twice(engine)

    async def scenario():
        owner, _, _ = _people(engine)
        built = _build(engine, owner, open_page=False)
        cookies = await _sign_in(built.app, engine, "owner")
        for number, name in SERVED:
            status, headers, _, payload = await _call(built.app, "GET", _path(number), cookies)
            assert status == 200, number
            assert headers["content-type"] == "application/pdf"
            assert headers["content-disposition"] == f'inline; filename="{name}"'
            with read_only(engine) as conn:
                rendered, _ = registry.render_number(company_ctx(conn), number)
            assert payload == rendered
        for missing in ("PK-2026-00099", "PKG-2026-00099"):
            status, _, _, _ = await _call(built.app, "GET", _path(missing), cookies)
            assert status == 404, missing

    asyncio.run(scenario())


def test_neither_document_is_served_while_the_warehouse_plugin_is_off(engine):
    packed_twice(engine)
    with engine.begin() as conn:
        disable_plugin(conn, "warehouse")

    async def scenario():
        owner, _, _ = _people(engine)
        built = _build(engine, owner, open_page=False)
        cookies = await _sign_in(built.app, engine, "owner")
        for number, _ in SERVED:
            status, _, _, _ = await _call(built.app, "GET", _path(number), cookies)
            assert status == 404, number

    asyncio.run(scenario())
