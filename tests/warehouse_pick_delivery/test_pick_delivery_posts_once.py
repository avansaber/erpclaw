"""The worked example of a picked delivery: the picker works from bin A-01 and confirms the pick, which posts
nothing and moves no stock; the delivery that carries the pick posts cost of goods sold against inventory once, from
the picked bin, lowers the bin and the head, and marks the pick done with its delivery."""
from __future__ import annotations

from decimal import Decimal

from pick_delivery_books import (amounts, bin_stock, binned, confirm, deliver, delivery_id, figures, ledger_lines,
                                 lines, order, pick, pick_row, read)

CONFIRM_BOOK = ["Nothing posts to the books: the delivery posts."]


def test_the_confirm_posts_nothing_and_the_delivery_posts_once_from_the_picked_bin(engine):
    b = binned(engine)
    number = order(b, "Acme Corporation", ("Widget", "50"))
    pick(b, number)
    before = ledger_lines(b)

    shown, out = confirm(b, "PK-2026-00001")
    assert figures(shown) == {"Widget": ["50"]}
    assert lines(shown, "Pick list", "Widget") == [
        ["Pick list", "PK-2026-00001 for sales order SO-2026-00001 in Main Warehouse"],
        ["Widget", "50 unit picked: 50 from bin A-01"]]
    assert shown.card["books"] == CONFIRM_BOOK
    assert out.data == {"number": "PK-2026-00001"}
    assert ledger_lines(b) == before  # the confirm posts nothing
    assert b.head("Widget", "Main Warehouse") == (Decimal(100), Decimal("1200.00"))  # and moves no stock
    assert bin_stock(b) == [("bin_qty", "Main Warehouse | A-01 | Widget", "100")]
    row = pick_row(b, "PK-2026-00001")
    assert (row["status"], row["picked"], row["delivery_id"]) == ("picked", ["50"], None)

    shown, out = deliver(b, number, pick="PK-2026-00001",
                         items=[{"item": "Widget", "quantity": "50", "warehouse": "Main Warehouse"}])
    assert figures(shown)["Cost"] == ["600.00"]
    assert lines(shown, "Pick list", "Picked") == [["Pick list", "PK-2026-00001, picked in Main Warehouse"],
                                                   ["Picked", "50 from bin A-01"]]
    assert shown.card["filled_in"] == [{"field": "date", "value": shown.card["filled_in"][0]["value"],
                                        "why": "today", "text": shown.card["filled_in"][0]["text"]}]
    assert out.data == {"number": "DN-2026-00001", "order": "SO-2026-00001", "status": "delivered"}
    did = delivery_id(b, "DN-2026-00001")
    assert b.posting("sales_delivery", did) == [("1131", None, Decimal("0.00"), Decimal("600.00")),
                                               ("5100", None, Decimal("600.00"), Decimal("0.00"))]
    assert ledger_lines(b) == before + 2  # cost of goods sold against inventory, once
    assert b.head("Widget", "Main Warehouse") == (Decimal(50), Decimal("600.00"))
    assert bin_stock(b) == [("bin_qty", "Main Warehouse | A-01 | Widget", "50")]
    row = pick_row(b, "PK-2026-00001")
    assert (row["status"], row["delivery_id"]) == ("done", did)

    got = read(b, "get_pick_list", pick="PK-2026-00001")
    assert got.data == {"number": "PK-2026-00001", "order": "SO-2026-00001", "status": "done",
                        "warehouse": "Main Warehouse"}
    assert amounts(got) == [("to_pick", "Widget | A-01", "50"), ("picked", "Widget | A-01", "50")]
    assert amounts(read(b, "get_bin_stock", item="Widget")) == [
        ("bin_qty", "Main Warehouse | A-01 | Widget", "50"), ("bin_value", "Main Warehouse | A-01 | Widget", "600.00")]
    b.verify()


def test_a_pick_of_stock_in_no_bin_lowers_no_bin(engine):
    from pick_delivery_books import fresh

    b = fresh(engine)
    number = order(b, "Hooli", ("Widget", "30"))
    pick(b, number)
    shown, _ = confirm(b, "PK-2026-00001")
    assert lines(shown, "Widget") == [["Widget", "30 unit picked: 30 from no bin"]]
    shown, out = deliver(b, number, pick="pk-2026-00001")
    assert lines(shown, "Picked") == [["Picked", "30 from no bin"]]
    assert figures(shown)["Cost"] == ["360.00"]
    assert out.data["status"] == "delivered"
    assert b.head("Widget", "Main Warehouse") == (Decimal(70), Decimal("840.00"))
    assert pick_row(b, "PK-2026-00001")["status"] == "done"
