"""The bins of a warehouse never hold more of an item than the warehouse has. A delivery without a pick takes only
the unassigned rest (the warehouse's stock less what its bins hold): with every widget in bin A-01 it is refused as
`bin_required`, at the card and at the commit, and writes nothing; with 80 outside a bin it delivers 30 and leaves the
bin as it was, so a count of the bin matches the books. A delivery with a pick from A-01 lowers the bin as before.

The worked example: 100 widgets at 12.00 in Main Warehouse."""
from __future__ import annotations

from decimal import Decimal

from bin_rest_books import (amounts, approved, bin_stock, binned, card, confirm, deliver, fresh, ledger_lines, order,
                            not_committed, pick, places, put, read, refused, stock_lines)

D = Decimal
SAID = ("Widget in Main Warehouse is in bin A-01 (100 unit); only 0 unit are outside a bin. Deliver it with a pick "
        "list, or move it out of the bin first.")


def test_a_delivery_without_a_pick_of_goods_all_in_a_bin_is_refused_at_the_card(engine):
    b = binned(engine)
    number = order(b, "Acme Corporation", ("Widget", "30"))
    before = ledger_lines(b)
    no = refused(b, "deliver_order", {"order": number})
    assert (no.code, str(no)) == ("bin_required", SAID)
    assert no.data["bins"] == ["A-01"] and no.data["outside"] == "0"
    assert ledger_lines(b) == before
    assert stock_lines(b, "sales_delivery") == 0
    assert b.head("Widget", "Main Warehouse") == (D(100), D("1200.00"))
    assert bin_stock(b) == [("bin_qty", "Main Warehouse | A-01 | Widget", "100")]


def test_a_delivery_card_whose_goods_went_into_a_bin_since_is_refused_at_the_commit(engine):
    b = fresh(engine, "Rest Co")
    number = order(b, "Acme Corporation", ("Widget", "30"))
    shown = card(b, "deliver_order", order=number)
    approved(b, "add_bin", warehouse="Main Warehouse", code="A-01")
    put(b, "Widget", "100", "A-01")
    before = ledger_lines(b)
    out = not_committed(b, shown)  # the approval reads the card again and meets the bin rule
    assert out.text == f"Something changed since that card was made, so nothing was saved: {SAID}"
    assert ledger_lines(b) == before
    assert stock_lines(b, "sales_delivery") == 0
    assert b.head("Widget", "Main Warehouse") == (D(100), D("1200.00"))
    assert places(b, "Widget") == {"A-01": D(100), "unassigned": D(0)}


def test_a_delivery_without_a_pick_takes_the_unassigned_rest_and_the_bin_count_matches(engine):
    b = fresh(engine, "Rest Co")
    approved(b, "add_bin", warehouse="Main Warehouse", code="A-01")
    put(b, "Widget", "20", "A-01")
    number = order(b, "Acme Corporation", ("Widget", "30"))
    _, out = deliver(b, number)
    assert out.data["status"] == "delivered"
    assert b.head("Widget", "Main Warehouse") == (D(70), D("840.00"))
    assert places(b, "Widget") == {"A-01": D(20), "unassigned": D(50)}

    before = ledger_lines(b)
    no = refused(b, "record_stock_count",
                 {"lines": [{"item": "Widget", "warehouse": "Main Warehouse", "bin": "A-01", "counted": "20"}]})
    assert (no.code, str(no)) == ("count_matches", "The count matches the books: 20 Widget in bin A-01 of Main "
                                                   "Warehouse. Nothing to adjust.")
    assert ledger_lines(b) == before  # nothing posts
    assert b.head("Widget", "Main Warehouse") == (D(70), D("840.00"))
    assert amounts(read(b, "get_bin_stock", item="Widget")) == [
        ("bin_qty", "Main Warehouse | A-01 | Widget", "20"), ("bin_value", "Main Warehouse | A-01 | Widget", "240.00"),
        ("bin_qty", "Main Warehouse | unassigned | Widget", "50"),
        ("bin_value", "Main Warehouse | unassigned | Widget", "600.00")]
    b.verify()


def test_a_second_line_cannot_take_what_the_first_left_in_the_bin(engine):
    b = fresh(engine, "Rest Co")
    approved(b, "add_bin", warehouse="Main Warehouse", code="A-01")
    put(b, "Widget", "70", "A-01")
    number = order(b, "Acme Corporation", ("Widget", "20"), ("Widget", "20"))
    no = refused(b, "deliver_order", {"order": number})
    assert no.code == "bin_required"
    assert "only 10 unit are outside a bin" in str(no)  # the first line took 20 of the 30
    assert b.head("Widget", "Main Warehouse") == (D(100), D("1200.00"))


def test_a_delivery_with_a_pick_from_the_bin_lowers_the_bin_as_before(engine):
    b = binned(engine)
    number = order(b, "Acme Corporation", ("Widget", "30"))
    pick(b, number)
    confirm(b, "PK-2026-00001")
    _, out = deliver(b, number, pick="PK-2026-00001",
                     items=[{"item": "Widget", "quantity": "30", "warehouse": "Main Warehouse"}])
    assert out.data["status"] == "delivered"
    assert b.head("Widget", "Main Warehouse") == (D(70), D("840.00"))
    assert bin_stock(b) == [("bin_qty", "Main Warehouse | A-01 | Widget", "70")]
    assert places(b, "Widget") == {"A-01": D(70), "unassigned": D(0)}
    b.verify()


def test_the_issue_service_refuses_the_same_way_once_the_head_is_locked(engine):
    import pytest

    from erpclaw_core.common import Refusal
    from erpclaw_stock import service

    b = binned(engine)
    with b.engine.begin() as conn:
        ctx = b.ctx(conn)
        with pytest.raises(Refusal) as caught:
            service.issue(ctx, "sales_delivery", "none", ctx.today,  # no stock movement is dated after today
                          [{"item": b.ids["Widget"], "warehouse": b.ids["Main Warehouse"], "qty": "30"}],
                          trusted=service.Trusted("the issue service's own check"))
        conn.rollback()
    assert (caught.value.code, str(caught.value)) == ("bin_required", SAID)
    assert caught.value.data["line"] == 1
    assert stock_lines(b, "sales_delivery") == 0
    assert places(b, "Widget") == {"A-01": D(100), "unassigned": D(0)}
