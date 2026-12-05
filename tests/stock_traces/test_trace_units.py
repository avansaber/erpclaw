"""The trace reads without books: document words, live entries, grouping, status, texts and schemas."""
from __future__ import annotations

import json
from datetime import date, datetime, timezone
from decimal import Decimal

from erpclaw_stock import traces as tr


def _entry(idx, direction, qty, voucher_type="stock_goods_received", voucher_id="v1", seq=None,
           day=None, warehouse_id="w1", reverses=None):
    return {"id": f"e{idx}", "company_id": "c", "item_id": "i", "warehouse_id": warehouse_id,
            "posting_date": day or date(2026, 11, 15), "seq": seq if seq is not None else idx,
            "direction": direction, "qty": Decimal(qty),
            "voucher_type": voucher_type, "voucher_id": voucher_id,
            "reverses_entry_id": reverses,
            "created_at": datetime(2026, 11, 15, 10, idx, tzinfo=timezone.utc)}


def test_document_words_name_each_kind():
    assert tr.voucher_words("sales_invoice") == "a sales invoice"
    assert tr.voucher_words("sales_delivery") == "a sales delivery"
    assert tr.voucher_words("sales_credit_note") == "a sales credit note"
    assert tr.voucher_words("purchase_receipt") == "a purchase receipt"
    assert tr.voucher_words("purchase_return") == "a purchase return"
    assert tr.voucher_words("stock_goods_received") == "a goods receipt"
    assert tr.voucher_words("stock_move") == "a stock move"


def test_document_words_never_show_an_id():
    assert "v-9" not in tr.voucher_words("planted_sale")
    assert tr.voucher_words("planted_sale") == "a planted sale"


def test_live_entries_drop_a_reversed_entry_and_its_mirror():
    out = _entry(1, "out", "30", "sales_invoice", "inv1")
    mirror = _entry(2, "in", "30", "sales_invoice", "inv1-rev", reverses="e1")
    live = _entry(3, "in", "100", "stock_goods_received", "gr1")
    assert tr.live_entries([out, mirror, live]) == [live]


def test_live_entries_keep_a_return_against_its_issue():
    issue = _entry(1, "out", "30", "sales_invoice", "inv1")
    back = dict(_entry(2, "in", "10", "sales_credit_note", "cn1"), against_entry_id="e1")
    assert tr.live_entries([issue, back]) == [issue, back]


def test_grouped_sums_each_document_and_direction_in_order():
    entries = [_entry(1, "in", "100", "stock_goods_received", "gr1"),
               _entry(2, "out", "30", "sales_invoice", "inv1"),
               _entry(3, "out", "20", "sales_invoice", "inv2")]
    assert tr.grouped(entries) == [(("stock_goods_received", "gr1", "in"), Decimal("100")),
                                   (("sales_invoice", "inv1", "out"), Decimal("30")),
                                   (("sales_invoice", "inv2", "out"), Decimal("20"))]


def test_grouped_shows_a_move_out_before_its_in():
    entries = [_entry(2, "out", "30", "stock_move", "mv1", warehouse_id="w1"),
               _entry(3, "in", "30", "stock_move", "mv1", warehouse_id="w2")]
    assert tr.grouped(entries) == [(("stock_move", "mv1", "out"), Decimal("30")),
                                   (("stock_move", "mv1", "in"), Decimal("30"))]


def test_grouped_sums_two_lines_of_one_document():
    entries = [_entry(1, "out", "10", "sales_invoice", "inv1"),
               _entry(2, "out", "20", "sales_invoice", "inv1")]
    assert tr.grouped(entries) == [(("sales_invoice", "inv1", "out"), Decimal("30"))]


def test_serial_status_sold_and_on_hand():
    bought = _entry(1, "in", "1", "stock_goods_received", "gr1")
    sold = _entry(2, "out", "1", "sales_invoice", "inv1")
    assert tr.serial_status([bought]) == ("on_hand", "w1")
    assert tr.serial_status([bought, sold]) == ("sold", "w1")


def test_serial_status_follows_a_move_to_its_target():
    bought = _entry(1, "in", "1", "stock_goods_received", "gr1", warehouse_id="w1")
    out = _entry(2, "out", "1", "stock_move", "mv1", warehouse_id="w1")
    moved = _entry(3, "in", "1", "stock_move", "mv1", warehouse_id="w2")
    assert tr.serial_status([bought, out, moved]) == ("on_hand", "w2")


def test_serial_status_written_off_and_returned():
    bought = _entry(1, "in", "1", "stock_goods_received", "gr1")
    assert tr.serial_status([bought, _entry(2, "out", "1", "stock_write_off", "sw1")]) == ("written_off", "w1")
    assert tr.serial_status([bought, _entry(2, "out", "1", "purchase_return", "rt1")]) == ("returned", "w1")


def test_serial_status_back_on_hand_after_a_return():
    bought = _entry(1, "in", "1", "stock_goods_received", "gr1")
    sold = _entry(2, "out", "1", "sales_invoice", "inv1")
    back = _entry(3, "in", "1", "sales_credit_note", "cn1")
    assert tr.serial_status([bought, sold, back]) == ("on_hand", "w1")


def test_trace_text_matches_the_two_sale_story():
    text = tr.trace_text("A-77", "Glass Jar", date(2027, 6, 30),
                         ["in 100 by GR-2026-00001", "out 30 by INV-2026-00007",
                          "out 20 by INV-2026-00008"],
                         Decimal("50"), True)
    assert text == ("Lot A-77 of Glass Jar, expiring 30 Jun 2027: in 100 by GR-2026-00001; "
                    "out 30 by INV-2026-00007; out 20 by INV-2026-00008. 50 on hand. "
                    "Open each invoice for its customer.")


def test_trace_text_without_expiry_or_sale():
    text = tr.trace_text("Z-1", "Widget", None, ["in 10 by GR-2026-00001"], Decimal("10"), False)
    assert text == "Lot Z-1 of Widget: in 10 by GR-2026-00001. 10 on hand."


def test_serial_text_sold_and_on_hand():
    assert tr.serial_text("P-102", "Pump", "sold", "Main Warehouse",
                          ["in 1 by GR-2026-00001", "out 1 by INV-2026-00007"]) == (
        "Serial P-102 of Pump: sold from Main Warehouse. "
        "in 1 by GR-2026-00001; out 1 by INV-2026-00007.")
    assert tr.serial_text("P-101", "Pump", "on_hand", "Main Warehouse",
                          ["in 1 by GR-2026-00001"]) == (
        "Serial P-101 of Pump: on hand in Main Warehouse. in 1 by GR-2026-00001.")


def test_contracts_declare_their_amounts_and_fields():
    assert tr.TRACE_LOT.amounts == ("in", "out")
    assert tr.GET_SERIAL.amounts == ("in", "out")
    lot_schema = tr.TRACE_LOT.tool_schema()["function"]
    serial_schema = tr.GET_SERIAL.tool_schema()["function"]
    assert lot_schema["name"] == "trace_lot"
    assert set(lot_schema["parameters"]["required"]) == {"lot"}
    assert set(lot_schema["parameters"]["properties"]) == {"lot", "item"}
    assert serial_schema["name"] == "get_serial"
    assert set(serial_schema["parameters"]["required"]) == {"serial"}
    assert set(serial_schema["parameters"]["properties"]) == {"serial", "item"}
    for schema in (lot_schema, serial_schema):
        for prop in schema["parameters"]["properties"].values():
            assert prop["type"] == "string"


def test_tool_schema_sizes():
    lot = json.dumps(tr.TRACE_LOT.tool_schema(), sort_keys=True)
    serial = json.dumps(tr.GET_SERIAL.tool_schema(), sort_keys=True)
    assert len(lot) > 100 and len(serial) > 100


def test_declarations_place_both_tools_and_name_both_uses():
    areas = tr.DECLARES["tool_areas"]
    assert (areas["trace_lot"].area, areas["trace_lot"].place) == ("stock_setup", 50)
    assert (areas["get_serial"].area, areas["get_serial"].place) == ("stock_setup", 60)
    assert tr.DECLARES["uses"] == ["sales.voucher_numbers?", "purchases.voucher_numbers?"]
    assert [c.name for c in tr.CONTRACTS] == ["trace_lot", "get_serial"]
    assert tr.SERVICES == []
