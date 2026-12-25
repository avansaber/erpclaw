"""The purchases bill-lines service alone: states, expense lines and goods lines."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx

from landed_cost_books import DAY, company, play, record_bill, receive_gr, setup_books


def _read(engine, cid, bill: str) -> dict:
    from erpclaw_core.plugins import call_service

    with engine.connect() as conn:
        return call_service(company_ctx(conn, company_id=cid), "stock",
                            "purchases.bill_expense_lines", {"bill": bill})


def _account_id(engine, cid, number: str) -> str:
    with engine.connect() as conn:
        return conn.execute(select(m.account.c.id).where(
            m.account.c.company_id == cid, m.account.c.number == number)).scalar_one()


def test_submitted_bill_with_one_expense_line(engine):
    cid = company(engine)
    setup_books(engine, cid)
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "12.00"}])
    record_bill(engine, cid, [{"account": "6010", "amount": "60.00"}])
    found = _read(engine, cid, "BILL-2026-00001")
    assert found["number"] == "BILL-2026-00001"
    assert found["state"] == "submitted"
    assert found["currency"] == "USD"
    assert found["lines"] == [{"account": _account_id(engine, cid, "6010"), "number": "6010",
                               "name": "Freight In", "amount": "60.00", "books_amount": "60.00"}]


def test_draft_bill_answers_with_its_state(engine):
    cid = company(engine)
    setup_books(engine, cid)
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "12.00"}])
    record_bill(engine, cid, [{"account": "6010", "amount": "60.00"}], submit=False)
    found = _read(engine, cid, "BILL-2026-00001")
    assert found["state"] == "draft"
    assert [row["amount"] for row in found["lines"]] == ["60.00"]


def test_two_expense_lines_come_back_in_order(engine):
    cid = company(engine)
    setup_books(engine, cid)
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "12.00"}])
    play(engine, cid, {"name": "Travel", "parent": "6000", "number": "6020"}, "add_account")
    record_bill(engine, cid, [{"account": "6010", "amount": "60.00"},
                              {"account": "6020", "amount": "15.00"}])
    found = _read(engine, cid, "BILL-2026-00001")
    assert [(row["number"], row["name"], row["amount"]) for row in found["lines"]] == [
        ("6010", "Freight In", "60.00"), ("6020", "Travel", "15.00")]


def test_goods_lines_stay_out(engine):
    cid = company(engine)
    setup_books(engine, cid)
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "12.00"}])
    play(engine, cid, {"supplier": "Elm Bearing Foundry", "delivery_date": "2026-11-20",
                       "lines": [{"item": "Widget", "quantity": "10", "rate": "10.00"}]},
         "create_purchase_order")
    play(engine, cid, {"order": "PO-2026-00001", "lines": [{"item": "Widget", "received": "10"}],
                       "warehouse": "Main Warehouse", "date": DAY}, "receive_purchase_order")
    record_bill(engine, cid, [{"item": "Widget", "quantity": "2"}, {"account": "6010", "amount": "60.00"}])
    found = _read(engine, cid, "BILL-2026-00001")
    assert [(row["number"], row["amount"]) for row in found["lines"]] == [("6010", "60.00")]


def test_unknown_bill_is_refused(engine):
    cid = company(engine)
    setup_books(engine, cid)
    with pytest.raises(Refusal) as caught:
        _read(engine, cid, "BILL-2026-00999")
    assert caught.value.code == "bill_unknown"
