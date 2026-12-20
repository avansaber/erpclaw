"""Kit builds and unbuilds through the door: one card and one posting of inventory lines alone, the kit's value the
components' consumed cost to the cent, an unbuild at the build's own cost on a running total, the refusals of a
kit with no bill of materials, of a bill changed under an open card and of an unbuild beyond what is left; lots,
serials, units and bins passed through; and a delivery that takes the built kits once."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.plugins import REGISTRY
from erpclaw_manufacturing import tables as t
from erpclaw_stock import lots, serials
from erpclaw_stock import service as stock
from erpclaw_stock.bins import bin_quantities

from kit_books import MAIN, Kits  # tests/manufacturing is on the path

D = Decimal


@pytest.fixture
def kits(engine):
    k = Kits(engine)
    k.receive("Circuit Board", "1000", "0.01")  # 10.00
    k.receive("Copper Wire", "100", "0.0429")  # 4.29
    return k


def build_row(kits, number: str) -> dict:
    with kits.engine.connect() as conn:
        return dict(conn.execute(select(t.kit_build).where(t.kit_build.c.number == number)).mappings().one())


def test_build_1000_kits_from_14_29(kits):
    """Tests 12, 13, 3, 4 and 5. A kit with no bill of materials is refused and nothing posts (12). A build card made
    from revision 1, then a revision 2 saved, is refused at approval and nothing posts (13). 1,000 kits built from
    1,000 Circuit Board at 10.00 and 100 Copper Wire at 4.29 take exactly 14.29, the posting holds inventory lines
    alone, debit 14.29 and credits 10.00 and 4.29 (3), with no line on a cost-of-goods-sold account and cost of
    goods sold unchanged (4). Unbuilding 400 returns 4.00 and 1.72 against 5.72 of kits, 700 more is refused, and
    the other 600 return 6.00 and 2.57, leaving the kits at 0.00 (5)."""
    inventory = kits.main_account()
    cogs = kits.net("cost_of_goods_sold")
    refused = kits.refused("build_kit", item="Circuit Board", quantity="1")
    assert (refused["code"], refused["text"]) == ("mfg_no_bom", "Circuit Board has no bill of materials to build from.")
    assert kits.postings("mfg_kit_build") == 0

    kits.bom("Motor Housing Unit", ("Circuit Board", "1"), ("Copper Wire", "0.1"))
    stale = kits.card("build_kit", item="Motor Housing Unit", quantity="1000")
    kits.bom("Motor Housing Unit", ("Circuit Board", "1"), ("Copper Wire", "0.1"))  # revision 2, same lines
    out = kits.approve(stale)
    assert (out["kind"], out["code"]) == ("refusal", "mfg_bom_changed")
    assert "The bill of materials for Motor Housing Unit changed while this card was open." in out["text"]
    assert kits.postings("mfg_kit_build") == 0
    assert kits.held("Circuit Board") == ("1000", D("10.00")) and kits.held("Motor Housing Unit") == ("0", D("0"))

    card = kits.card("build_kit", item="Motor Housing Unit", quantity="1000")
    lines = dict(kits.rows(card))
    assert lines["Bill of materials"] == "revision 2"
    assert lines["Circuit Board"] == "1000 unit at book cost 10.00 USD"
    assert lines["Copper Wire"] == "100 unit at book cost 4.29 USD"
    assert lines["Kit value"] == "14.29 USD, the components' cost"
    posted = kits.approve(card)
    assert posted["kind"] == "posted", posted
    number = posted["data"]["number"]
    assert (number, posted["data"]["value"]) == ("KB-2026-00001", "14.29")
    voucher = posted["data"]["voucher_id"]
    assert kits.posting("mfg_kit_build", voucher) == [(inventory, "stock", D("14.29"), D("0")),
                                                      (inventory, "stock", D("0"), D("10.00")),
                                                      (inventory, "stock", D("0"), D("4.29"))]
    assert kits.held("Motor Housing Unit") == ("1000", D("14.29"))
    with kits.engine.connect() as conn:
        layer = conn.execute(select(stock.t.layer.c.value).join(stock.t.entry, stock.t.entry.c.id == stock.t.layer.c.entry_id)
                             .where(stock.t.entry.c.voucher_id == voucher)).scalar_one()
    assert layer == D("14.29")
    assert kits.held("Circuit Board") == ("0", D("0")) and kits.held("Copper Wire") == ("0", D("0"))
    assert all(kind != "cost_of_goods_sold" for _, kind, _, _ in kits.posting("mfg_kit_build", voucher))
    assert kits.net("cost_of_goods_sold") == cogs
    built = build_row(kits, number)
    assert (built["qty"], built["total_cost"], built["kit_line_no"]) == ("1000", "14.29", 3)
    kind = REGISTRY.plugins["manufacturing"].manifest.posting_types["mfg_kit_build"]
    assert (kind.moves, kind.undo, kind.undo_action) == ("protected", "unbuild the kit", "unbuild_kit")
    kits.verified()

    card = kits.card("unbuild_kit", build=number, quantity="400")
    lines = dict(kits.rows(card))
    assert lines["Circuit Board"] == "400 unit back at 4.00 USD"
    assert lines["Copper Wire"] == "40 unit back at 1.72 USD"
    assert lines["Kit value"] == "5.72 USD, the kits' cost on KB-2026-00001"
    first = kits.approve(card)
    assert (first["data"]["number"], first["data"]["value"]) == ("KB-2026-00002", "5.72")
    assert kits.posting("mfg_kit_unbuild", first["data"]["voucher_id"]) == [
        (inventory, "stock", D("4.00"), D("0")), (inventory, "stock", D("1.72"), D("0")),
        (inventory, "stock", D("0"), D("5.72"))]
    assert kits.held("Motor Housing Unit") == ("600", D("8.57"))
    assert kits.held("Circuit Board") == ("400", D("4.00")) and kits.held("Copper Wire") == ("40", D("1.72"))

    too_many = kits.refused("unbuild_kit", build=number, quantity="700")
    assert (too_many["code"], too_many["text"]) == (
        "mfg_unbuild_too_many", "Only 600 of the 1000 built on KB-2026-00001 can still be unbuilt.")

    rest = kits.play("unbuild_kit", build=number, quantity="600")
    assert kits.posting("mfg_kit_unbuild", rest["data"]["voucher_id"]) == [
        (inventory, "stock", D("6.00"), D("0")), (inventory, "stock", D("2.57"), D("0")),
        (inventory, "stock", D("0"), D("8.57"))]
    assert kits.held("Motor Housing Unit") == ("0", D("0"))
    assert kits.held("Circuit Board") == ("1000", D("10.00")) and kits.held("Copper Wire") == ("100", D("4.29"))
    assert kits.net("cost_of_goods_sold") == cogs
    assert kits.refused("unbuild_kit", build=number, quantity="1")["code"] == "mfg_unbuild_too_many"
    kits.verified()


def test_lot_serial_unit_and_bin(engine):
    """Test 6: one build where one component is taken from a named lot in a named bin, one by its serial, and one
    in its buying unit, and the kit goes into a named lot and bin. Each lands where it was named, and the kit's
    value still equals the components' consumed cost to the cent."""
    kits = Kits(engine)
    for name, marks in (("Gear", {"lot_tracked": True}), ("Sensor", {"serial_tracked": True}), ("Bolt", {}),
                        ("Control Box", {"lot_tracked": True})):
        kits.play("add_item", name=name, price="1.00", kind="stock", valuation_method="fifo", **marks)
        with engine.connect() as conn:
            kits.ids[name] = kits.item_id(conn, name)
    kits.play("add_unit", name="box", category="each", factor="10")
    kits.play("add_bin", warehouse=MAIN, code="B-01")
    kits.play("add_bin", warehouse=MAIN, code="K-01")
    kits.receive("Gear", "5", "3.3333", lot="G-1", expiry=date(2027, 6, 30))  # 16.67
    kits.receive("Gear", "5", "2.00", lot="G-2", expiry=date(2027, 1, 31))
    kits.play("move_between_bins", warehouse=MAIN, item="Gear", quantity="10", to_bin="B-01")
    kits.receive("Sensor", "2", "7.00", first_serial="S-1", serial_count="2")
    kits.receive("Bolt", "30", "0.3333")  # 10.00
    kits.bom("Control Box", ("Gear", "2"), ("Sensor", "1"), ("Bolt", "10"))

    card = kits.card("build_kit", item="Control Box", quantity="1", lot="CB-1", expiry="2027-12-31", bin="K-01",
                     components=[{"component": "Gear", "lot": "G-1", "bin": "B-01"},
                                 {"component": "Sensor", "serial": "S-2"},
                                 {"component": "Bolt", "unit": "box"}])
    lines = dict(kits.rows(card))
    assert lines["Gear"] == "2 each at book cost 6.67 USD"
    assert lines["Sensor"] == "1 each at book cost 7.00 USD"
    assert lines["Bolt"] == "10 each at book cost 3.33 USD"
    assert lines["Kit value"] == "17.00 USD, the components' cost"
    posted = kits.approve(card)
    assert posted["kind"] == "posted", posted
    assert posted["data"]["value"] == "17.00"
    assert kits.held("Control Box") == ("1", D("17.00"))
    with engine.connect() as conn:
        ctx = kits.ctx(conn)
        assert {h.number: stock.qty_text(h.qty) for h in lots.lots_on_hand(ctx, kits.ids["Gear"], kits.ids[MAIN])
                if h.qty > 0} == {"G-1": "3", "G-2": "5"}
        assert {h.number: (stock.qty_text(h.qty), h.value) for h in lots.lots_on_hand(
            ctx, kits.ids["Control Box"], kits.ids[MAIN]) if h.qty > 0} == {"CB-1": ("1", D("17.00"))}
        assert serials.status(ctx, "S-2", kits.ids["Sensor"])["status"] != "on_hand"
        assert serials.status(ctx, "S-1", kits.ids["Sensor"])["status"] == "on_hand"
        gears = {p["code"]: stock.qty_text(p["qty"]) for p in bin_quantities(ctx, kits.ids["Gear"],
                                                                              kits.ids[MAIN])["bins"]}
        boxes = {p["code"]: stock.qty_text(p["qty"]) for p in bin_quantities(ctx, kits.ids["Control Box"],
                                                                              kits.ids[MAIN])["bins"]}
        unit = conn.execute(select(stock.t.entry.c.unit, stock.t.entry.c.unit_qty, stock.t.entry.c.qty).where(
            stock.t.entry.c.voucher_id == posted["data"]["voucher_id"],
            stock.t.entry.c.item_id == kits.ids["Bolt"])).one()
    assert gears["B-01"] == "8" and boxes["K-01"] == "1"
    assert (unit.unit, stock.qty_text(unit.unit_qty), stock.qty_text(unit.qty)) == ("box", "1", "10")
    assert kits.held("Bolt") == ("20", D("6.67")) and kits.held("Sensor") == ("1", D("7.00"))
    kits.verified()


def test_a_build_and_a_delivery_never_take_goods_twice(kits):
    """Test 7: 10 kits built, then delivered on a sales order: the components left once, at the build, and the kits
    once, at the delivery; cost of goods sold is the kits' built cost alone."""
    cogs = kits.net("cost_of_goods_sold")
    kits.bom("Motor Housing Unit", ("Circuit Board", "1"), ("Copper Wire", "0.1"))
    built = kits.play("build_kit", item="Motor Housing Unit", quantity="10")
    assert built["data"]["value"] == "0.14"
    assert kits.held("Circuit Board") == ("990", D("9.90")) and kits.held("Copper Wire") == ("99", D("4.25"))
    order = kits.play("create_sales_order", customer="Acme Corporation", delivery_date="2026-11-30",
                      items=[{"item": "Motor Housing Unit", "quantity": "10"}])["data"]["number"]
    kits.play("deliver_order", order=order)
    assert kits.held("Motor Housing Unit") == ("0", D("0"))
    assert kits.held("Circuit Board") == ("990", D("9.90")) and kits.held("Copper Wire") == ("99", D("4.25"))
    assert kits.net("cost_of_goods_sold") - cogs == D("0.14")
    with kits.engine.connect() as conn:
        outs = conn.execute(select(stock.t.entry.c.item_id, stock.t.entry.c.voucher_type).where(
            stock.t.entry.c.company_id == kits.company, stock.t.entry.c.direction == "out")).all()
    taken = sorted((next(n for n, i in kits.ids.items() if i == item), vtype) for item, vtype in outs)
    assert taken == [("Circuit Board", "mfg_kit_build"), ("Copper Wire", "mfg_kit_build"),
                     ("Motor Housing Unit", "sales_delivery")]
    kits.verified()
