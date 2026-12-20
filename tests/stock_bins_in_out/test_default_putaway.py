"""The default bin of an item in a warehouse, every step through the door: a receipt line that names no bin puts its
goods away into the item's default bin for the warehouse the line goes to, whole, and the card names that bin. A
named bin always wins. A default bin made inactive since leaves the goods outside bins, with words on the card, and
the receipt still posts. Both receipt paths, the purchase receipt and goods received, apply the same default.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "stock_count_sheets"))

from bin_count_books import D, HOME, SUPPLIER, binned, books, item, received  # noqa: E402

from erpclaw_core import door, models as m  # noqa: E402
from erpclaw_core.db import read_only  # noqa: E402
from erpclaw_stock import tables as t  # noqa: E402

EAST = "East Store"
IN_A = "No bin was named, so the goods go into bin A-01, the default bin for Widget in Main Warehouse."
IN_B = "No bin was named, so the goods go into bin B-02, the default bin for Widget in Main Warehouse."
NOT_ACTIVE = ("No bin was named, and bin A-01, the default bin for Widget in Main Warehouse, is not active, so "
              "nothing is put away: 50 each stay outside bins.")


def _rows(shown: dict) -> dict[str, str]:
    return {row["label"]: row["value"] for row in shown["rows"]}


def _read(engine, card_id: str) -> set[tuple[str, str]]:
    """The rows a card's approval compares."""
    with read_only(engine) as conn:
        stored = conn.execute(select(m.approval.c.read_set_json).where(m.approval.c.id == card_id)).scalar_one()
    return {(table, key) for table, key, _ in json.loads(stored)}


def _default_rows(engine) -> list[str]:
    with read_only(engine) as conn:
        return list(conn.execute(select(t.default_bin.c.id)).scalars())


def _default_of(engine, warehouse: str) -> str:
    """The id of Widget's stored default in the warehouse named."""
    with read_only(engine) as conn:
        return conn.execute(select(t.default_bin.c.id).join(
            t.warehouse, t.warehouse.c.id == t.default_bin.c.warehouse_id).where(
            t.warehouse.c.name == warehouse)).scalar_one()


def _ordered(b, quantity: str) -> str:
    """A purchase order of Widget at 12.00, by card; its number."""
    _, posted = b.post("create_purchase_order", supplier=SUPPLIER, delivery_date="2026-11-20",
                       lines=[{"item": "Widget", "quantity": quantity, "rate": "12.00"}])
    return posted["data"]["number"]


def test_receipt_with_no_bin_lands_in_default(engine, monkeypatch):
    """Tests 1, 2, 4, 5 and 7, through the purchase receipt: Widget's default bin in Main Warehouse is A-01. A
    receipt of 50 with no bin puts all 50 into A-01 and its card names the bin; a line that names B-02 puts all 50
    there; each line of a receipt goes whole into one bin; a bin of East Store is refused as Widget's default in
    Main Warehouse; a second set changes the default, and a card shown before it goes stale."""
    b = books(engine, monkeypatch)
    item(b, "Widget")
    b.post("add_warehouse", name=EAST)
    binned(b, "A-01", "B-02")
    binned(b, "E-01", warehouse=EAST)

    # a bin of another warehouse is never a default here, and nothing is stored
    no = b.refused("set_default_bin", item="Widget", warehouse=HOME, bin="E-01")
    assert (no["code"], no["field"]) == ("bin_unknown", "bin")
    assert no["text"] == ("E-01 is a bin of East Store, not of Main Warehouse. Main Warehouse's bins are A-01, "
                          "B-02.")
    assert _default_rows(engine) == []

    shown, posted = b.post("set_default_bin", item="Widget", warehouse=HOME, bin="A-01")
    assert shown["title"] == "Set a default bin"
    assert _rows(shown) == {"Company": "Stark Manufacturing", "Item": "Widget", "Warehouse": HOME,
                            "Default bin": "A-01",
                            "Receipts": "A receipt line of Widget into Main Warehouse that names no bin is put away "
                                        "into A-01."}
    assert posted["text"] == "Bin A-01 is now the default bin for Widget in Main Warehouse."
    no = b.refused("set_default_bin", item="Widget", warehouse=HOME, bin="a-01")
    assert (no["code"], no["text"]) == ("change_missing",
                                        "Bin A-01 is already the default bin for Widget in Main Warehouse.")

    # tests 1 and 5: 50 with no bin go whole into A-01; the card names it, and its approval reads the default
    shown, posted = b.post("receive_purchase_order", order=_ordered(b, "50"),
                           lines=[{"item": "Widget", "received": "50"}])
    rows = _rows(shown)
    assert rows["Widget @ A-01"] == "50 put away into bin A-01, 50 each there after"
    assert rows["Default bin"] == IN_A
    [default] = _default_rows(engine)
    assert ("stock_default_bin", default) in _read(engine, shown["card_id"])
    assert posted["text"].endswith("600.00 USD.")
    assert b.places("Widget") == {"A-01": D("50"), "B-02": D("0"), "unassigned": D("0")}
    assert b.head("Widget") == (D("50"), D("600.00"))

    # a named bin wins, and the card says nothing of the default
    shown, _ = b.post("receive_purchase_order", order=_ordered(b, "50"),
                      lines=[{"item": "Widget", "received": "50", "bin": "B-02"}])
    assert "Default bin" not in _rows(shown)
    assert _rows(shown)["Widget @ B-02"] == "50 put away into bin B-02, 50 each there after"
    assert b.places("Widget") == {"A-01": D("50"), "B-02": D("50"), "unassigned": D("0")}

    # one order line received on two lines: each line goes whole into its one bin
    order = _ordered(b, "50")
    shown, _ = b.post("receive_purchase_order", order=order, lines=[
        {"line": 1, "received": "30", "bin": "B-02"}, {"line": 1, "received": "20"}])
    assert [row["label"] for row in shown["rows"] if "@" in row["label"] or row["label"] == "Default bin"] == [
        "Widget @ B-02", "Widget @ A-01", "Default bin"]
    assert b.places("Widget") == {"A-01": D("70"), "B-02": D("80"), "unassigned": D("0")}

    # a card shown with A-01 goes stale when the default moves to B-02; the next receipt lands in B-02
    order = _ordered(b, "10")
    old = b.card("receive_purchase_order", order=order, lines=[{"item": "Widget", "received": "10"}])
    assert _rows(old)["Default bin"] == IN_A
    shown, posted = b.post("set_default_bin", item="Widget", warehouse=HOME, bin="B-02")
    assert _rows(shown)["Default bin"] == "A-01 → B-02"
    assert posted["text"] == "Bin B-02 is now the default bin for Widget in Main Warehouse."
    assert _default_rows(engine) == [default]  # one default per item and warehouse: the same row changed
    fresh = door.approve(engine, old["card_id"], old["digest"], b.owner)
    assert (fresh["kind"], fresh["replaces"]) == ("card", True)  # the old card is replaced, and nothing posted
    assert b.places("Widget") == {"A-01": D("70"), "B-02": D("80"), "unassigned": D("0")}
    assert _rows(fresh)["Widget @ B-02"] == "10 put away into bin B-02, 90 each there after"
    assert _rows(fresh)["Default bin"] == IN_B
    b.approve(fresh)
    assert b.places("Widget") == {"A-01": D("70"), "B-02": D("90"), "unassigned": D("0")}


def test_goods_received_with_no_bin_lands_in_default(engine, monkeypatch):
    """Tests 6 and 3: goods received with no bin go into Widget's default bin A-01, and the card names it; a named
    bin wins there too, and a default in East Store leaves Main Warehouse's receipts as they were. Once A-01 is
    made inactive, a default cannot be set to it, and a receipt with no bin, by either path, names A-01, puts
    nothing away and posts."""
    b = books(engine, monkeypatch)
    item(b, "Widget")
    b.post("add_warehouse", name=EAST)
    binned(b, "A-01", "B-02")
    binned(b, "E-01", warehouse=EAST)
    b.post("set_default_bin", item="Widget", warehouse=EAST, bin="E-01")

    # a default of East Store is not one of Main Warehouse
    received(b, {"item": "Widget", "quantity": "10", "rate": "12.00"})
    assert b.places("Widget") == {"A-01": D("0"), "B-02": D("0"), "unassigned": D("10")}

    # 50 with no bin go into A-01, and the card names it
    b.post("set_default_bin", item="Widget", warehouse=HOME, bin="A-01")
    fields = {"supplier": SUPPLIER, "warehouse": HOME, "settlement": "still_owed",
              "lines": [{"item": "Widget", "quantity": "50", "rate": "12.00"}]}
    shown, posted = b.post("record_goods_received", **fields)
    rows = _rows(shown)
    assert rows["Widget @ A-01"] == ("50 each at 12.00 USD per each; into bin A-01 of Main Warehouse (0 in the bin, "
                                     "10 on hand now): 600.00 USD")
    assert rows["Default bin"] == IN_A
    assert ("stock_default_bin", _default_of(engine, HOME)) in _read(engine, shown["card_id"])
    assert b.places("Widget") == {"A-01": D("50"), "B-02": D("0"), "unassigned": D("10")}
    shown, _ = b.post("record_goods_received", **{**fields, "lines": [
        {"item": "Widget", "quantity": "5", "rate": "12.00", "bin": "B-02"}]})
    assert "Default bin" not in _rows(shown)
    assert b.places("Widget") == {"A-01": D("50"), "B-02": D("5"), "unassigned": D("10")}

    # A-01 emptied and made inactive; it cannot be a default now
    b.post("move_between_bins", warehouse=HOME, item="Widget", quantity="50", from_bin="A-01", to_bin="B-02")
    b.post("rename_bin", warehouse=HOME, bin="A-01", active=False)
    no = b.refused("set_default_bin", item="Widget", warehouse=HOME, bin="A-01")
    assert (no["code"], no["field"], no["text"]) == ("bin_inactive", "bin",
                                                     "Bin A-01 is not active, so it cannot be a default bin.")

    # goods received with no bin stay outside bins, the card says why, and the receipt posts
    shown, posted = b.post("record_goods_received", **fields)
    rows = _rows(shown)
    assert rows["Widget"].startswith("50 each at 12.00 USD per each; into Main Warehouse (65 on hand now)")
    assert rows["Default bin"] == NOT_ACTIVE
    assert posted["text"].endswith("600.00 USD.")
    assert b.places("Widget") == {"A-01": D("0"), "B-02": D("55"), "unassigned": D("60")}

    # the purchase receipt says the same, and posts
    shown, posted = b.post("receive_purchase_order", order=_ordered(b, "50"),
                           lines=[{"item": "Widget", "received": "50"}])
    rows = _rows(shown)
    assert rows["Default bin"] == NOT_ACTIVE
    assert not [label for label in rows if "@" in label]
    assert posted["text"].endswith("600.00 USD.")
    assert b.places("Widget") == {"A-01": D("0"), "B-02": D("55"), "unassigned": D("110")}
    assert b.head("Widget") == (D("165"), D("1980.00"))
