"""Reversing a landed cost: its stored on-hand share goes back from stock to freight.

The reversal takes back exactly what each line put into stock, gives it back to the bill's expense
account, and leaves the landed cost as it was, marked reversed. The receipt lines and the bill are then
free: a corrected landed cost can spread over the same receipt, and the bill cancels.
"""
from __future__ import annotations

import pytest

from erpclaw_core import approvals
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import call_service

from landed_cost_books import (book_figures, check_ok, company, figures, head_of, landed_posting, play,
                               propose, read_landed, receive_gr, record_bill, sell, setup_books)
from landed_cost_reversal_books import (BACK, balance, landed_cost_id, reversal_posting, spread,
                                        stock_rows)

METHODS = ["moving_average", "fifo"]
WIDGET = ("Widget", "Main Warehouse")


@pytest.mark.parametrize("method", METHODS)
def test_reversal_takes_back_the_stored_share(engine, method):
    cid = company(engine)
    spread(engine, cid, method)
    card = propose(engine, cid, BACK, "reverse_landed_cost")
    assert card.status == "card", card.text
    assert figures(card, "Widget (GR-2026-00001 line 1)") == ["6", "36.00", "24.00"]
    assert figures(card, "Back to freight") == ["60.00"]
    assert sorted(book_figures(card)) == ["24.00", "36.00", "60.00"]
    books = card.card["books"]
    assert "6010 Freight In: debit 60.00 USD" in books, books
    assert [said for said in books if said.startswith("1300 ")][0].endswith(": credit 36.00 USD"), books
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text, out.data)
    assert out.text == "Reversed LC-2026-00001: 60.00 USD goes back to freight.", out.text
    assert head_of(engine, cid, *WIDGET) == ("6", "72.00")
    assert reversal_posting(engine, cid, "LC-2026-00001") == [("1300", "credit", "36.00"), ("5100", "credit", "24.00"),
                                                              ("6010", "debit", "60.00")]
    assert balance(engine, cid, "6010") == "60.00"
    check_ok(engine, cid)
    _, sold = sell(engine, cid, "Widget", "6", "20.00")
    assert head_of(engine, cid, *WIDGET) == ("0", "0.00")
    assert balance(engine, cid, "1300") == "0.00"
    check_ok(engine, cid)


@pytest.mark.parametrize("method", METHODS)
def test_a_corrected_landed_cost_after_the_reversal(engine, method):
    cid = company(engine)
    spread(engine, cid, method)
    play(engine, cid, BACK, "reverse_landed_cost")
    args = {"receipts": ["GR-2026-00001"], "charge": "50.00", "bill": "BILL-2026-00001"}
    card = propose(engine, cid, args)
    assert card.status == "card", card.text
    assert figures(card, "Widget (GR-2026-00001 line 1)") == ["10", "6", "50.00", "30.00", "20.00"]
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    assert out.data["number"] == "LC-2026-00002"
    assert landed_posting(engine, cid, "LC-2026-00002") == [("1300", "debit", "30.00"), ("5100", "debit", "20.00"),
                                                            ("6010", "credit", "50.00")]
    assert head_of(engine, cid, *WIDGET) == ("6", "102.00")
    assert balance(engine, cid, "6010") == "10.00"
    listed = read_landed(engine, cid)
    assert listed.text.splitlines() == [
        "LC-2026-00001 | GR-2026-00001 line 1: share 60.00, 36.00 to stock, 24.00 to cost of goods, "
        "reversed on 26 Oct 2026",
        "LC-2026-00002 | GR-2026-00001 line 1: share 50.00, 30.00 to stock, 20.00 to cost of goods"], listed.text
    check_ok(engine, cid)


def test_an_all_sold_landed_cost_reverses_out_of_cost_of_goods(engine):
    cid = company(engine)
    setup_books(engine, cid, method="fifo")
    receive_gr(engine, cid, [{"item": "Gizmo", "quantity": "10", "rate": "40.00"}])
    sell(engine, cid, "Gizmo", "10", "60.00")
    record_bill(engine, cid, [{"account": "6010", "amount": "60.00"}])
    play(engine, cid, {"receipts": ["GR-2026-00001"], "charge": "60.00", "bill": "BILL-2026-00001"})
    assert landed_posting(engine, cid, "LC-2026-00001") == [("5100", "debit", "60.00"), ("6010", "credit", "60.00")]
    card = propose(engine, cid, BACK, "reverse_landed_cost")
    assert card.status == "card", card.text
    assert figures(card, "Gizmo (GR-2026-00001 line 1)") == ["0", "0.00", "60.00"]
    assert figures(card, "Back to freight") == ["60.00"]
    entries, postings, marks = stock_rows(engine, cid)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text, out.data)
    assert out.text == "Reversed LC-2026-00001: 60.00 USD goes back to freight."
    assert stock_rows(engine, cid) == (entries, postings + 1, marks + 1)
    assert reversal_posting(engine, cid, "LC-2026-00001") == [("5100", "credit", "60.00"), ("6010", "debit", "60.00")]
    with engine.connect() as conn:
        found = call_service(company_ctx(conn, company_id=cid), "purchases", "stock.landed_costs_of_bill",
                             {"bill": "BILL-2026-00001"})
    assert found == {"numbers": [], "ids": [landed_cost_id(engine, cid, "LC-2026-00001")]}
    check_ok(engine, cid)


@pytest.mark.parametrize("method", METHODS)
def test_the_bill_cancels_once_its_landed_cost_is_reversed(engine, method):
    cid = company(engine)
    spread(engine, cid, method)
    play(engine, cid, BACK, "reverse_landed_cost")
    with engine.connect() as conn:
        found = call_service(company_ctx(conn, company_id=cid), "purchases", "stock.landed_costs_of_bill",
                             {"bill": "BILL-2026-00001"})
    assert found == {"numbers": [], "ids": [landed_cost_id(engine, cid, "LC-2026-00001")]}
    out = play(engine, cid, {"bill": "BILL-2026-00001"}, "cancel_bill")[1]
    assert out.status == "committed"
    assert balance(engine, cid, "6010") == "0.00"
    assert balance(engine, cid, "1300") == "72.00"
    check_ok(engine, cid)


@pytest.mark.parametrize("method", METHODS)
def test_a_second_reversal_is_refused(engine, method):
    cid = company(engine)
    spread(engine, cid, method)
    play(engine, cid, BACK, "reverse_landed_cost")
    before = stock_rows(engine, cid)
    with pytest.raises(Refusal) as caught:
        propose(engine, cid, BACK, "reverse_landed_cost")
    assert caught.value.code == "already_reversed", caught.value.message
    assert caught.value.message == "LC-2026-00001 has already been reversed."
    assert stock_rows(engine, cid) == before
    assert head_of(engine, cid, *WIDGET) == ("6", "72.00")
    check_ok(engine, cid)


@pytest.mark.parametrize("method", METHODS)
def test_an_unknown_number_offers_the_live_ones(engine, method):
    cid = company(engine)
    spread(engine, cid, method)
    with pytest.raises(Refusal) as caught:
        propose(engine, cid, {"landed_cost": "LC-2026-00009"}, "reverse_landed_cost")
    assert caught.value.code == "landed_cost_unknown", caught.value.message
    assert caught.value.message == ("I can't find landed cost 'LC-2026-00009'. The newest landed costs are: "
                                    "LC-2026-00001. Which one?")
    assert caught.value.options == ["LC-2026-00001"]


@pytest.mark.parametrize("method", METHODS)
def test_a_receipt_with_a_landed_cost_still_refuses_its_reversal(engine, method):
    cid = company(engine)
    spread(engine, cid, method)
    with pytest.raises(Refusal) as caught:
        propose(engine, cid, {"delivery": "GR-2026-00001"}, "reverse_goods_received")
    assert caught.value.code == "not_latest", caught.value.message
    play(engine, cid, BACK, "reverse_landed_cost")
    with pytest.raises(Refusal) as caught:
        propose(engine, cid, {"delivery": "GR-2026-00001"}, "reverse_goods_received")
    assert caught.value.code == "not_latest", caught.value.message


@pytest.mark.parametrize("method", METHODS)
def test_a_reversal_before_the_landed_cost_is_refused(engine, method):
    cid = company(engine)
    spread(engine, cid, method)
    before = stock_rows(engine, cid)
    with pytest.raises(Refusal) as caught:
        propose(engine, cid, {"landed_cost": "LC-2026-00001", "date": "2026-10-25"}, "reverse_landed_cost")
    assert caught.value.code == "reversal_before_original", caught.value.message
    assert stock_rows(engine, cid) == before
    assert head_of(engine, cid, *WIDGET) == ("6", "108.00")
    check_ok(engine, cid)
