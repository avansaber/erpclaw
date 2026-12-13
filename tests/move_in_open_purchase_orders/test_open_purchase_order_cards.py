"""The open purchase order card: what it shows, what it makes, and the old number on the order reads."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from erpclaw_core import door
from erpclaw_core import models as m

from open_purchase_order_books import (BOARDS, FREIGHT, books, card_of, create_order, id_of, open_order,  # noqa: F401
                                       order_lines, order_row, posting_count, run, values)


def test_an_open_purchase_order_comes_in_with_its_old_number(books):
    eng, owner = books
    before = posting_count(eng)
    card = card_of(eng, owner, open_order(BOARDS))
    assert card["title"] == "Import an open purchase order"
    assert values(card, "Supplier") == ["Elm Bearing Foundry"]
    assert values(card, "Old number") == ["OLD-PO-7"]
    assert values(card, "Item") == ["10 x Circuit Board @ 30.00 = 300.00"]
    assert values(card, "Total") == ["300.00 USD"]
    assert values(card, "Delivery date") == ["20 Nov 2026"]
    assert values(card, "Warehouse") == ["Main Warehouse"]
    assert [b["text"] for b in card["books"]] == ["Nothing posts to the books."]
    assert card["warnings"] == []
    assert card["filled_in"] == []
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": "PO-2026-00001", "total": "300.00"}
    assert posted["text"] == ("Imported open purchase order OLD-PO-7 from Elm Bearing Foundry as PO-2026-00001: "
                              "300.00 USD, for delivery by 20 Nov 2026.")
    assert posting_count(eng) == before
    row = order_row(eng, "PO-2026-00001")
    assert (row["status"], row["order_date"], row["import_ref"]) == ("submitted", date(2026, 11, 15), "OLD-PO-7")
    assert (Decimal(row["untaxed"]), Decimal(row["tax"]), Decimal(row["total"])) == (
        Decimal("300.00"), Decimal("0.00"), Decimal("300.00"))
    [line] = order_lines(eng, "PO-2026-00001")
    from erpclaw_stock import tables as st
    assert line["warehouse_id"] == id_of(eng, st.warehouse, "Main Warehouse")
    assert line["expected_date"] == date(2026, 11, 20)


def test_a_stock_line_and_a_service_line_come_in_together(books):
    eng, owner = books
    card, posted = run(eng, owner, open_order(
        [*BOARDS, {"item": FREIGHT, "quantity": "1", "rate": "60.00", "account": "5120"}]))
    assert values(card, "Item") == ["10 x Circuit Board @ 30.00 = 300.00",
                                    "1 x Freight @ 60.00 = 60.00, account 5120 Freight-In"]
    assert values(card, "Total") == ["360.00 USD"]
    assert posted["data"] == {"number": "PO-2026-00001", "total": "360.00"}
    board, freight = order_lines(eng, "PO-2026-00001")
    assert board["account_id"] is None and board["warehouse_id"] is not None
    with eng.connect() as conn:
        from sqlalchemy import select
        number = conn.execute(select(m.account.c.number).where(m.account.c.id == freight["account_id"])).scalar_one()
    assert (number, freight["warehouse_id"]) == ("5120", None)


def test_the_order_reads_give_the_old_number(books):
    eng, owner = books
    run(eng, owner, open_order(BOARDS))
    made, _, _ = create_order(eng, owner, [{"item": "Copper Wire", "quantity": "5", "rate": "18.00"}])
    assert made == "PO-2026-00002"
    got = door.act(eng, "get_purchase_order", {"order": "PO-2026-00001"}, owner)
    assert got["data"]["import_ref"] == "OLD-PO-7"
    assert ", old number OLD-PO-7" in got["text"]
    other = door.act(eng, "get_purchase_order", {"order": "PO-2026-00002"}, owner)
    assert other["data"]["import_ref"] is None
    assert "old number" not in other["text"]
    listed = door.act(eng, "list_purchase_orders", {"status": "all"}, owner)
    refs = {r["number"]: r["import_ref"] for r in listed["data"]["orders"]}
    assert refs == {"PO-2026-00001": "OLD-PO-7", "PO-2026-00002": None}
