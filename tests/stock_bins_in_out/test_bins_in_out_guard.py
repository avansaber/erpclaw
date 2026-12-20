"""The bins guard: before a commit that changed a warehouse's stock of an item, or one of its bins, ends, the bins
hold no more of the item than the warehouse has. It refuses only a commit that makes the excess larger than it was
before, read under the head lock before the commit's first change, so books that already hold an excess are not
locked. An approved commit registers it there; a trusted write registers it on its Trusted, whose caller runs it.

The worked example: 100 widgets at 12.00 in Main Warehouse, all of them in bin A-01, and 10 more received."""
from __future__ import annotations

from decimal import Decimal

import pytest

from bins_in_out_books import (approved, books, card, not_committed, places, put, received, returning)
from rule_books import DAY

from erpclaw_core.common import Refusal
from erpclaw_stock import goods_in, service as s, tables as t

D = Decimal
SAID = ("The bins of Main Warehouse would hold more Widget than the warehouse has, so nothing was saved. Move the "
        "goods out of the bin first.")


def _receive(b, voucher: str, qty: str) -> None:
    """Goods received into Main Warehouse by a trusted write, which runs its checks before it commits."""
    trusted = s.Trusted("the bins guard tests' goods received")
    with b.engine.begin() as conn:
        ctx = b.ctx(conn)
        s.receive(ctx, voucher, b.ids["Widget"], b.ids["Main Warehouse"], qty, "12.00", DAY, trusted=trusted)
        trusted.verify(ctx)


def _return(b, qty: str) -> s.Trusted:
    """A trusted return out of goods received under `rc-guard`, which writes no bin, and the bins guard its Trusted
    holds, run; rolled back, as the return's own posting is never made here. Its Trusted."""
    trusted = s.Trusted("the bins guard tests' return")
    with b.engine.connect() as conn:
        ctx = b.ctx(conn)
        try:
            s.return_out(ctx, "purchase_return", "rt-guard", DAY, "rc-guard", 1, qty, trusted=trusted)
            trusted.checks[s.BINS_CHECK](ctx)
        finally:
            conn.rollback()
    return trusted


def _bin_holds(b, code: str, qty: str) -> None:
    """Make the bin hold the quantity outright, as books written before the guard may."""
    with b.engine.begin() as conn:
        bin_id = conn.execute(t.bin.select().where(t.bin.c.company_id == b.company, t.bin.c.code == code)).first().id
        conn.execute(t.bin_stock.update().where(t.bin_stock.c.company_id == b.company,
                                                t.bin_stock.c.bin_id == bin_id).values(qty=qty))


@pytest.fixture
def b(engine):
    books_ = books(engine, ("A-01", "100"))
    _receive(books_, "rc-guard", "10")
    return books_


def test_a_trusted_write_that_would_leave_bins_above_the_warehouse_is_refused(b):
    put(b, "Widget", "10", "A-01")
    with pytest.raises(Refusal) as caught:
        _return(b, "3")
    assert (caught.value.code, str(caught.value)) == ("bins_above_stock", SAID)
    assert caught.value.data == {"item": "Widget", "warehouse": "Main Warehouse"}
    assert b.head("Widget", "Main Warehouse") == (D("110"), D("1320.00"))


def test_a_trusted_write_that_keeps_the_bins_within_the_warehouse_passes(b):
    trusted = _return(b, "3")
    assert s.BINS_CHECK in trusted.checks


def test_books_that_already_hold_an_excess_are_not_locked(b):
    _bin_holds(b, "A-01", "115")  # 5 more in the bin than the 110 on hand
    with pytest.raises(Refusal) as caught:
        _return(b, "3")  # the excess would grow to 8
    assert caught.value.code == "bins_above_stock"
    approved(b, "move_between_bins", warehouse="Main Warehouse", item="Widget", quantity="5", from_bin="A-01",
             to_bin="B-01")
    _receive(b, "rc-more", "2")  # the excess shrinks to 3
    assert b.head("Widget", "Main Warehouse") == (D("112"), D("1344.00"))
    assert places(b, "Widget") == {"A-01": D("110"), "B-01": D("5"), "unassigned": D("-3")}


def test_an_approved_commit_that_would_leave_bins_above_the_warehouse_is_refused(engine, monkeypatch):
    b = books(engine, ("A-01", "100"))
    number = received(b, "10")  # no bin of its own, so a return with no bin takes the stock outside bins
    put(b, "Widget", "10", "A-01")
    monkeypatch.setattr(goods_in, "check_outside", lambda *args, **kwargs: [])  # only the guard is left
    shown = card(b, "return_to_supplier", **returning(number, {"item": "Widget", "quantity": "3"}))
    out = not_committed(b, shown)
    assert (out.status, out.text) == ("refused", f"Nothing was saved: {SAID}")
    assert b.head("Widget", "Main Warehouse") == (D("110"), D("1320.00"))
    assert places(b, "Widget") == {"A-01": D("110"), "B-01": D("0"), "unassigned": D("0")}
