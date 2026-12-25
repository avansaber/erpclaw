"""A freight posting shows its number in the books' readers, not a bare id.

The freight (landed cost) has its own table, so the stock number lookup answers its two posting types: the
freight and its undo. The general ledger then shows LC-2026-00001 on the lines of both, and a search by that
number finds the posting of the freight.
"""
from __future__ import annotations

from erpclaw_core import door
from erpclaw_core.document_numbers import posting_of_number
from erpclaw_core.common import company_ctx
from erpclaw_core.voucher_numbers import VoucherNumbersIn
from erpclaw_stock import numbers

from landed_cost_books import company, play
from landed_cost_reversal_books import BACK, landed_cost_id, spread


def _ledger_lines(engine, account: str):
    owner = door.person(engine)
    res = door.act(engine, "get_report", {
        "report": "general_ledger", "account": account,
        "period": {"kind": "from_to", "start": "2026-10-01", "end": "2026-10-31"}}, owner)
    assert res["kind"] == "read", res
    return res["data"]["lines"]


def test_the_general_ledger_shows_the_freight_number_for_the_freight_and_its_undo(engine):
    cid = company(engine)
    spread(engine, cid, "fifo")
    play(engine, cid, BACK, "reverse_landed_cost")
    lines = _ledger_lines(engine, "6010")
    vouchers = [line["voucher"] for line in lines]
    assert vouchers.count("LC-2026-00001") == 2, vouchers
    assert not any(v.startswith("stock_landed_cost") for v in vouchers), vouchers


def test_the_number_lookup_answers_both_freight_postings_and_the_number(engine):
    cid = company(engine)
    spread(engine, cid, "moving_average")
    freight = landed_cost_id(engine, cid, "LC-2026-00001")
    pairs = [{"voucher_type": "stock_landed_cost", "voucher_id": freight},
             {"voucher_type": "stock_landed_cost:reversal", "voucher_id": freight}]
    with engine.connect() as conn:
        ctx = company_ctx(conn, company_id=cid)
        by_pair = numbers.voucher_numbers_fn(ctx, VoucherNumbersIn(pairs=pairs))
        by_number = numbers.voucher_numbers_fn(ctx, VoucherNumbersIn(number="LC-2026-00001"))
    assert sorted((n["voucher_type"], n["number"]) for n in by_pair["numbers"]) == [
        ("stock_landed_cost", "LC-2026-00001"), ("stock_landed_cost:reversal", "LC-2026-00001")]
    assert by_number["posting"] == {"voucher_type": "stock_landed_cost", "voucher_id": freight}


def test_a_search_by_the_freight_number_finds_the_freight_posting(engine):
    cid = company(engine)
    spread(engine, cid, "fifo")
    freight = landed_cost_id(engine, cid, "LC-2026-00001")
    with engine.connect() as conn:
        ctx = company_ctx(conn, company_id=cid)
        found = posting_of_number(ctx, "transactions", "LC-2026-00001")
    assert found is not None
    assert (found["voucher_type"], found["voucher_id"]) == ("stock_landed_cost", freight)
