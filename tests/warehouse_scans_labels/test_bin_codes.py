"""A bin's barcode: stock's lookup answers its bin (and no item) for another plugin, an item's code still answers its
item, and remove_barcode takes a bin's code off the bin by card."""
from __future__ import annotations

import pytest
from scan_label_books import approved, bin_code, binned, card, lines

from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import call_service


def _resolve(b, text: str) -> dict:
    with b.engine.connect() as conn:
        return call_service(company_ctx(conn, company_id=b.company), "warehouse", "stock.resolve_barcode",
                            {"text": text})


def test_a_bin_code_resolves_to_its_bin_and_is_removed_by_card(engine):
    b = binned(engine)
    bin_code(b, "BIN-A01")
    found = _resolve(b, " BIN-A01 ")
    assert found["item"] is None and found["unit"] is None
    assert (found["code"], found["kind"]) == ("BIN-A01", "plain")
    assert (found["bin"]["code"], found["bin"]["warehouse_name"]) == ("A-01", "Main Warehouse")
    shown = card(b, "remove_barcode", code="BIN-A01")
    assert lines(shown, "Barcode", "Bin") == [["Barcode", "BIN-A01 (plain)"], ["Bin", "bin A-01 in Main Warehouse"]]
    _, done = approved(b, "remove_barcode", code="BIN-A01")
    assert done.text == "Removed barcode BIN-A01 from bin A-01 in Main Warehouse."
    assert done.data == {"code": "BIN-A01", "bin": "bin A-01 in Main Warehouse"}
    with pytest.raises(Refusal) as gone:
        _resolve(b, "BIN-A01")
    assert gone.value.code == "scan_unknown"


def test_an_item_code_still_answers_its_item(engine):
    b = binned(engine)
    approved(b, "add_barcode", code="W-1", item="Widget", type="plain")
    found = _resolve(b, "W-1")
    assert found["item"]["name"] == "Widget" and found["bin"] is None and found["unit"] is None
