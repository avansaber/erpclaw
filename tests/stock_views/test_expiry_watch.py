"""The expiry watch: lots on hand that expire within thirty days or have expired."""
from __future__ import annotations

from datetime import date

from erpclaw_core.common import company_ctx
from stock_view_helpers import company, make_item, make_supplier, make_warehouse, receive

DAY = "2026-10-20"
AS_OF = date(2026, 11, 1)


def _watch(engine, cid, day):
    from erpclaw_stock import expiry_watch as watch

    with engine.connect() as conn:
        return watch.due_work_fn(company_ctx(conn, company_id=cid), watch.DueWorkIn(date=day))


def _receive_lots(engine, cid):
    make_warehouse(engine, cid, "Main Warehouse", default=True)
    make_item(engine, cid, "Glass Jar", rate="5.00", method="fifo", lot_tracked=True)
    make_supplier(engine, cid, "Elm Bearing Foundry")
    receive(engine, cid, "Elm Bearing Foundry",
            [{"item": "Glass Jar", "quantity": "100", "rate": "5.00",
              "lot": "A-77", "expiry": "2026-11-25"}],
            DAY, warehouse="Main Warehouse")
    receive(engine, cid, "Elm Bearing Foundry",
            [{"item": "Glass Jar", "quantity": "50", "rate": "5.00",
              "lot": "OLD-9", "expiry": "2026-10-01"}],
            DAY, warehouse="Main Warehouse")


def test_coming_and_expired_lots_are_listed(engine):
    cid = company(engine)
    _receive_lots(engine, cid)
    assert _watch(engine, cid, AS_OF) == {
        "count": 2,
        "summary": ("1 lot has expired and 1 lot expires within 30 days: OLD-9 of Glass Jar, 50 in Main "
                    "Warehouse, expired on 01 Oct 2026; A-77 of Glass Jar, 100 in Main Warehouse, "
                    "on 25 Nov 2026.")}


def test_a_lot_on_the_horizon_counts_and_a_later_one_does_not(engine):
    cid = company(engine)
    make_warehouse(engine, cid, "Main Warehouse", default=True)
    make_item(engine, cid, "Glass Jar", rate="5.00", method="fifo", lot_tracked=True)
    make_supplier(engine, cid, "Elm Bearing Foundry")
    receive(engine, cid, "Elm Bearing Foundry",
            [{"item": "Glass Jar", "quantity": "10", "rate": "5.00",
              "lot": "EDGE-1", "expiry": "2026-12-01"}],
            DAY, warehouse="Main Warehouse")
    receive(engine, cid, "Elm Bearing Foundry",
            [{"item": "Glass Jar", "quantity": "10", "rate": "5.00",
              "lot": "LATE-1", "expiry": "2026-12-02"}],
            DAY, warehouse="Main Warehouse")
    assert _watch(engine, cid, AS_OF) == {
        "count": 1,
        "summary": "1 lot expires within 30 days: EDGE-1 of Glass Jar, 10 in Main Warehouse, on 01 Dec 2026."}


def test_no_due_lots_give_a_zero_count(engine):
    cid = company(engine)
    make_warehouse(engine, cid, "Main Warehouse", default=True)
    make_item(engine, cid, "Glass Jar", rate="5.00", method="fifo", lot_tracked=True)
    make_supplier(engine, cid, "Elm Bearing Foundry")
    receive(engine, cid, "Elm Bearing Foundry",
            [{"item": "Glass Jar", "quantity": "100", "rate": "5.00",
              "lot": "A-77", "expiry": "2027-06-30"}],
            DAY, warehouse="Main Warehouse")
    assert _watch(engine, cid, AS_OF) == {"count": 0, "summary": "No lots expire within 30 days."}


def test_no_lots_at_all_give_a_zero_count(engine):
    cid = company(engine)
    assert _watch(engine, cid, AS_OF) == {"count": 0, "summary": "No lots expire within 30 days."}
