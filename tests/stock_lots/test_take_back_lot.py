"""A lot on a customer return's seam is refused, never dropped.

The take-back seams `preview_return` and `return_in` do not hand a lot to the
service, so a lot set on them is refused `stock_field_unsupported` before any
read, and nothing is written. Without a lot the return goes back into the lot
the goods left from. The supplier return names the lot in its allowed fields,
so the same check lets it pass.
"""
from __future__ import annotations

from sqlalchemy import func, select

import pytest

from erpclaw_core.common import Refusal
from erpclaw_stock import ReturnIn, preview_return, return_in
from erpclaw_stock import tables as t
from erpclaw_stock.pass_through import refuse_unfilled

from lot_support import DAY, check_ok, ctx_of, make_books, receive_lot, sell, setup_schema


WORDS = "Lot numbers on customer returns are not in ERPClaw yet."


def _entries(books) -> int:
    with books["engine"].connect() as conn:
        return conn.execute(select(func.count()).select_from(t.entry).where(
            t.entry.c.company_id == books["company"])).scalar()


@pytest.fixture
def sold(engine):
    """Twenty Glass Jars received into lot A-1 at 5.00, and eight of them sold."""
    setup_schema(engine)
    books = make_books(engine)
    receive_lot(books, books["jars"], "20", "5.00", lot="A-1", expiry="2027-03-31")
    voucher, _ = sell(books, books["jars"], "8")
    return books, voucher


@pytest.mark.parametrize("seam", [preview_return, return_in])
def test_a_lot_on_a_customer_return_is_refused_and_writes_nothing(sold, seam):
    books, voucher = sold
    before = _entries(books)
    inp = ReturnIn(voucher_type="sales_credit_note", voucher="cn-x", posting_date=DAY,
                   original={"voucher": voucher, "line": 1}, qty="2", lot="A-1")
    with books["engine"].begin() as conn:
        with pytest.raises(Refusal) as caught:
            seam(ctx_of(conn, books), inp)
    assert caught.value.code == "stock_field_unsupported"
    assert caught.value.data == {"field": "lot"}
    assert str(caught.value) == WORDS
    assert _entries(books) == before
    check_ok(books)


def test_a_customer_return_without_a_lot_goes_back_into_its_lot(sold):
    books, voucher = sold
    inp = ReturnIn(voucher_type="sales_credit_note", voucher="cn-x", posting_date=DAY,
                   original={"voucher": voucher, "line": 1}, qty="2")
    with books["engine"].connect() as conn:
        out = preview_return(ctx_of(conn, books), inp)
    assert out["cost"] == "10.00"
    assert [row["label"] for row in out["card_rows"]] == ["Lot A-1"]


def test_the_take_back_check_passes_a_lot_the_seam_allows():
    original = {"voucher": "gr-x", "line": 1}
    refuse_unfilled({"original": original, "lot": "A-1", "unit": "box"}, ("lot", "unit"))
    refuse_unfilled({"original": original, "lot": ""}, ())
    refuse_unfilled({"lot": "A-1"}, ())  # a seam with no original line: the service reads the lot
    with pytest.raises(Refusal) as caught:
        refuse_unfilled({"original": original, "lot": "A-1", "serial": "S-1"}, ())
    assert caught.value.data == {"field": "lot"}  # the take-back field is refused first
