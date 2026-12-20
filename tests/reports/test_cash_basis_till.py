"""Profit and loss on a cash basis for the till.

A counter sale's cash rounding and a till's counted difference are cash in the drawer, so they count on their own
date, and so do their reversals.
"""
from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from tests.pos.scenarios import Counter
from tests.reports.test_profit_and_loss_cash_basis import (  # noqa: F401  (books is a fixture)
    NOV, OCT, TODAY, _leaves, _pl, books)

OCT_TO_TODAY = (OCT[0], TODAY)


def _cash(books, window):
    return _leaves(_pl(books, window, "cash"))


@pytest.mark.parametrize("rate, sold, returned", [
    ("12.98", {"4210": "0.02"}, {"4210": "0.02", "6511": "0.02"}),
    ("12.96", {"6511": "0.01"}, {"4210": "0.01", "6511": "0.01"}),
])
def test_the_rounding_of_a_counter_return_counts_on_its_date(books, rate, sold, returned):
    eng, _, monkeypatch = books
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-10-10")
    till = Counter(eng).start()
    sale = till.approve(till.sale(lines=[dict(item="Gift Wrap", quantity="1", rate=rate, taxes=[])]))["data"]
    assert {k: v for k, v in _cash(books, OCT).items() if k != "4100"} == sold
    till.play("return_counter_sale", sale=sale["number"], everything=True, tender="cash")
    assert {k: v for k, v in _cash(books, OCT).items() if k != "4100"} == returned


def test_a_counter_return_at_a_cash_step_counts_both_roundings(books):
    eng, _, monkeypatch = books
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-10-10")
    till = Counter(eng).start()  # the till's cash step is 0.05
    sale = till.approve(till.sale(lines=[dict(item="Gift Wrap", quantity="2", rate="12.99", taxes=[])]))["data"]
    # 25.98 is taken and given back, each time as 26.00 in cash.
    assert _cash(books, OCT) == {"4100": "25.98", "4210": "0.02"}
    till.play("return_counter_sale", sale=sale["number"], everything=True, tender="cash")
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    october = _pl(books, OCT, "cash")
    assert _leaves(october) == {"4210": "0.02", "6511": "0.02"}
    assert [october["data"][key] for key in ("income_total", "expense_total", "profit")] == ["0.02", "0.02", "0.00"]
    # The accrual basis shows the sale and the return on their own lines.
    assert _leaves(_pl(books, OCT)) == {"4100": "25.98", "4130": "-25.98", "4210": "0.02", "6511": "0.02"}


def _reverse_postings(books, voucher_type, day):
    """Reverse every posting of the type, as the ledger does it: the till has no card of its own for this."""
    eng = books[0]
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        ids = conn.execute(select(m.posting.c.id).where(
            m.posting.c.company_id == ctx.company_id, m.posting.c.voucher_type == voucher_type)
            .order_by(m.posting.c.seq)).scalars().all()
        assert ids
        for posting_id in ids:
            ledger.reverse(ctx, posting_id, date.fromisoformat(day))


def test_a_tills_rounding_and_counted_difference_count_on_their_date(books):
    eng, _, monkeypatch = books
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-10-10")
    till = Counter(eng).start()
    for rate in ("12.98", "12.96"):  # paid as 13.00 and 12.95 at a cash step of 0.05
        till.approve(till.sale(lines=[dict(item="Gift Wrap", quantity="1", rate=rate, taxes=[])]))
    till.play("close_till_session", session=till.session, counted_cash="125.00")  # 125.95 expected
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    october = {"4100": "25.94", "4210": "0.02", "6511": "0.01", "6512": "0.95"}
    assert _cash(books, OCT) == october
    assert _leaves(_pl(books, OCT)) == october

    _reverse_postings(books, "pos_rounding", "2026-11-03")
    assert _cash(books, NOV) == {"4210": "-0.02", "6511": "-0.01"}
    _reverse_postings(books, "pos_session_close", "2026-11-04")
    assert _cash(books, ("2026-11-04", "2026-11-04")) == {"6512": "-0.95"}
    assert _cash(books, OCT) == october
    assert _cash(books, OCT_TO_TODAY) == {"4100": "25.94"}


def test_a_drawer_counted_over_is_a_negative_cost(books):
    eng, _, monkeypatch = books
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-10-10")
    till = Counter(eng).start()
    till.play("close_till_session", session=till.session, counted_cash="100.40")
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    assert _cash(books, OCT) == {"6512": "-0.40"}
