"""Stock's lot and serial read services answer the rows of stock's own functions: the lots in pick order with their
expiry and expired mark, and the serials on hand by number. They are called here as the warehouse calls them."""
from __future__ import annotations

from datetime import date

from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import call_service
from erpclaw_stock import lots, serials

from pick_books import fresh, receive_goods, tracked_item


def _ask(b, conn, service: str, item: str) -> tuple:
    ctx = company_ctx(conn, company_id=b.company)
    return ctx, call_service(ctx, "warehouse", f"stock.{service}", {"item": item, "warehouse": b.ids["Main Warehouse"]})


def _item_id(b, conn, name: str) -> str:
    from erpclaw_core.masters import find_item

    return find_item(company_ctx(conn, company_id=b.company), name)["id"]


def test_the_lots_come_in_pick_order_as_the_lot_functions_give_them(engine):
    b = fresh(engine)
    tracked_item(b, "Glass Jar", lot_tracked=True)
    receive_goods(b, "Glass Jar", "40", "5.00", lot="E-2", expiry="2027-06-30")
    receive_goods(b, "Glass Jar", "10", "5.00", lot="N-1")
    receive_goods(b, "Glass Jar", "40", "5.00", lot="E-1", expiry="2027-01-31")
    receive_goods(b, "Glass Jar", "5", "5.00", lot="OLD-X", expiry="2026-01-01")
    with engine.connect() as conn:
        jar = _item_id(b, conn, "Glass Jar")
        ctx, got = _ask(b, conn, "lots_on_hand", jar)
        hands = lots.order_for_pick(lots.lots_on_hand(ctx, jar, b.ids["Main Warehouse"]))
    assert [r["number"] for r in got["lots"]] == ["OLD-X", "E-1", "E-2", "N-1"]
    assert got["lots"] == [{"lot": h.lot_id, "number": h.number,
                            "expiry": h.expiry.isoformat() if h.expiry else None, "qty": format(h.qty.normalize(), "f"),
                            "expired": lots.expired(h.number, h.expiry, ctx.today)} for h in hands]
    assert [r["expired"] for r in got["lots"]] == [True, False, False, False]
    assert got["lots"][0]["expiry"] == date(2026, 1, 1).isoformat()


def test_the_serials_are_the_serial_functions_rows_by_number(engine):
    b = fresh(engine)
    tracked_item(b, "Pump", serial_tracked=True)
    receive_goods(b, "Pump", "2", "100.00", first_serial="P-201", serial_count=2)
    receive_goods(b, "Pump", "1", "100.00", serial="P-105")
    with engine.connect() as conn:
        pump = _item_id(b, conn, "Pump")
        ctx, got = _ask(b, conn, "serials_on_hand", pump)
        held = serials.on_hand(ctx, pump, b.ids["Main Warehouse"])
    assert [r["number"] for r in got["serials"]] == ["P-105", "P-201", "P-202"]
    assert {r["serial"]: {"number": r["number"], "lot_id": r["lot"]} for r in got["serials"]} == {
        sid: {"number": row["number"], "lot_id": row["lot_id"]} for sid, row in held.items()}


def test_an_item_with_no_lots_answers_none(engine):
    b = fresh(engine)
    with engine.connect() as conn:
        _, got = _ask(b, conn, "lots_on_hand", b.ids["Widget"])
        _, none = _ask(b, conn, "serials_on_hand", b.ids["Widget"])
    assert got == {"lots": []} and none == {"serials": []}
