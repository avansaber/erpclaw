"""A code a package holds: refused as a stock barcode for an item or a bin, in the pack's own words, at the card
and again at the commit; another case is another code. Two cards for one code, an add card and a pack card,
give the code once. While the warehouse plugin is off, no package check runs."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import select

from scan_label_books import approved, binned, card, pack, packages, picked, refused

from erpclaw_core import approvals
from erpclaw_core.common import company_ctx
from erpclaw_core.db import metadata
from erpclaw_core.plugins import call_service, disable_plugin
import pytest

WORDS = "BOX-1 is already the barcode of package PKG-2026-00001."


def _packed(engine):
    """Bin A-01 holding Widget, and a pick of 10 packed into BOX-1: package PKG-2026-00001."""
    b = binned(engine)
    number = picked(b, "Acme Corporation", ("Widget", "10"))
    pack(b, number, ("Widget", "10"), barcode="BOX-1")
    return b, number


def _package_by_barcode(b, code: str) -> dict:
    with b.engine.connect() as conn:
        return call_service(company_ctx(conn, company_id=b.company), "stock",
                            "warehouse.package_by_barcode", {"code": code})


def _stock_barcode(b, code: str):
    table = metadata.tables["stock_barcode"]
    with b.engine.connect() as conn:
        row = conn.execute(select(table).where(table.c.company_id == b.company,
                                               table.c.code == code)).mappings().first()
    return None if row is None else dict(row)


def test_a_code_a_package_holds_is_refused_for_an_item(engine):
    b, _ = _packed(engine)
    out = refused(b, "add_barcode", {"code": "BOX-1", "item": "Widget", "type": "plain"})
    assert out.code == "barcode_exists"
    assert out.args[0] == WORDS
    assert out.data["field"] == "code" and out.data["package"] == "PKG-2026-00001"
    assert _stock_barcode(b, "BOX-1") is None


def test_a_code_a_package_holds_is_refused_for_a_bin(engine):
    b, _ = _packed(engine)
    out = refused(b, "add_barcode", {"code": " BOX-1 ", "bin": "A-01", "warehouse": "Main Warehouse",
                                    "type": "plain"})
    assert out.code == "barcode_exists"
    assert out.args[0] == WORDS
    assert out.data["field"] == "code" and out.data["package"] == "PKG-2026-00001"
    assert _stock_barcode(b, "BOX-1") is None


def test_another_case_of_a_package_code_is_another_code(engine):
    b, _ = _packed(engine)
    _, out = approved(b, "add_barcode", code="box-1", item="Widget", type="plain")
    assert out.data == {"code": "box-1", "item": "Widget"}
    assert [(p["number"], p["barcode"]) for p in packages(b)] == [("PKG-2026-00001", "BOX-1")]


def test_a_barcode_card_made_before_the_pack_is_superseded(engine):
    b, _ = _packed(engine)
    first = card(b, "add_barcode", code="BOX-9", item="Widget", type="plain")
    second = picked(b, "Hooli", ("Widget", "10"))
    pack(b, second, ("Widget", "10"), barcode="BOX-9")
    out = approvals.approve(b.engine, first.approval_id, first.digest)
    assert out.status == "superseded" and out.data["code"] == "barcode_exists"
    assert _stock_barcode(b, "BOX-9") is None
    assert [(p["number"], p["barcode"]) for p in packages(b)] == [("PKG-2026-00001", "BOX-1"),
                                                                    ("PKG-2026-00002", "BOX-9")]


@pytest.mark.postgres_only("row locks")
def test_an_add_card_and_a_pack_card_for_one_code_give_it_once(engine):
    b = binned(engine)
    number = picked(b, "Acme Corporation", ("Widget", "10"))
    add_card = card(b, "add_barcode", code="BOX-7", item="Widget", type="plain")
    pack_card = card(b, "pack_pick", pick=number,
                     lines=[{"item": "Widget", "quantity": "10"}], barcode="BOX-7")
    with ThreadPoolExecutor(max_workers=2) as pool:
        outs = list(pool.map(lambda c: approvals.approve(b.engine, c.approval_id, c.digest),
                             [add_card, pack_card]))
    assert [o.status for o in outs].count("committed") == 1
    lost = [o for o in outs if o.status != "committed"]
    assert len(lost) == 1 and lost[0].data["code"] == "barcode_exists"
    held_by_stock = _stock_barcode(b, "BOX-7") is not None
    held_by_package = [p["barcode"] for p in packages(b)] == ["BOX-7"]
    assert held_by_stock != held_by_package


def test_the_package_lookup_answers_the_package_number_or_none(engine):
    b, _ = _packed(engine)
    assert _package_by_barcode(b, " BOX-1 ") == {"package": "PKG-2026-00001"}
    assert _package_by_barcode(b, "box-1") == {"package": None}
    assert _package_by_barcode(b, "NONE") == {"package": None}
    assert _package_by_barcode(b, "") == {"package": None}


def test_while_the_warehouse_plugin_is_off_a_package_code_can_be_added(engine):
    b, _ = _packed(engine)
    with b.engine.begin() as conn:
        disable_plugin(conn, "warehouse")
    _, out = approved(b, "add_barcode", code="BOX-1", item="Widget", type="plain")
    assert out.data == {"code": "BOX-1", "item": "Widget"}
