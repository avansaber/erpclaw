"""The recategorize refusal names a way the engine accepts, and following it works.

A protected landed cost is fixed by reversing the landed cost and recording it
again. A protected sales return is fixed by delivering the goods again against
the order and recording the return again. Both follow-throughs post.

Two guards pin why the words matter: a journal still refuses a stock account,
so a journal entry could never move a stock line back; and delivering against
an order cancelled after its return refuses with words that say why.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from sqlalchemy import select

TESTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TESTS / "landed_cost"))
sys.path.insert(0, str(TESTS / "sales_returns"))

from erpclaw_core import approvals, ledger  # noqa: E402
from erpclaw_core import models as m  # noqa: E402
from erpclaw_core.common import Refusal, company_ctx  # noqa: E402
from erpclaw_core.plugins import REGISTRY  # noqa: E402
from erpclaw_sales import tables as sales_tables  # noqa: E402
from erpclaw_stock import tables as stock_tables  # noqa: E402

from landed_cost_books import check_ok, company, play  # noqa: E402
from landed_cost_reversal_books import BACK, LANDED, spread  # noqa: E402
from sales_return_books import deliver, fresh  # noqa: E402
from sales_return_books import order as sales_order  # noqa: E402
from sales_return_books import returns  # noqa: E402


def refused(engine, cid, contract, args) -> Refusal:
    """The refusal proposing the card raises."""
    with pytest.raises(Refusal) as caught:
        approvals.propose(engine, REGISTRY.contracts[contract], args, company_id=cid)
    return caught.value


def seq_and_line(engine, cid, voucher_type, voucher_id, number) -> tuple[str, int]:
    """The posting's number as text and the line number of its line on the account named."""
    with engine.connect() as conn:
        ctx = company_ctx(conn, company_id=cid)
        posting = ledger.posting_for_voucher(ctx, voucher_type, voucher_id)
        line_no = conn.execute(select(m.ledger_entry.c.line_no).join(
            m.account, m.account.c.id == m.ledger_entry.c.account_id).where(
            m.ledger_entry.c.posting_id == posting["id"],
            m.account.c.company_id == cid,
            m.account.c.number == number)).scalar_one()
    return str(posting["seq"]), line_no


def test_landed_cost_words_are_followed(engine):
    cid = company(engine)
    spread(engine, cid, "moving_average")
    play(engine, cid, {"name": "Travel", "parent": "6000", "number": "6020"}, "add_account")
    with engine.connect() as conn:
        voucher_id = conn.execute(select(stock_tables.landed_cost.c.id).where(
            stock_tables.landed_cost.c.company_id == cid,
            stock_tables.landed_cost.c.number == "LC-2026-00001")).scalar_one()
    seq, line = seq_and_line(engine, cid, "stock_landed_cost", voucher_id, "6010")
    caught = refused(engine, cid, "recategorize_transaction",
                     {"voucher": seq, "line": line, "account": "6020"})
    assert caught.code == "document_has_undo", caught.message
    assert caught.message == (f"{seq} is a landed cost; to fix it, reverse the landed cost "
                              "and record it again."), caught.message
    _, reversed_out = play(engine, cid, BACK, "reverse_landed_cost")
    assert reversed_out.status == "committed", reversed_out.text
    _, recorded = play(engine, cid, LANDED)
    assert recorded.data["number"] == "LC-2026-00002", recorded.text
    check_ok(engine, cid)


def test_sales_return_words_are_followed(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    b = fresh(engine)
    number = sales_order(b, qty="4")
    note = deliver(b, number)
    returns(b, note, "Copper Wire", "1")
    with b.engine.connect() as conn:
        voucher_id = conn.execute(select(sales_tables.return_.c.id).where(
            sales_tables.return_.c.company_id == b.company,
            sales_tables.return_.c.number == "SR-2026-00001")).scalar_one()
    seq, line = seq_and_line(engine, b.company, "sales_return", voucher_id, "5100")
    caught = refused(engine, b.company, "recategorize_transaction",
                     {"voucher": seq, "line": line, "account": "6300"})
    assert caught.code == "document_has_undo", caught.message
    assert caught.message == (f"{seq} is a sales return; to fix it, deliver the goods again "
                              "against the order and record it again."), caught.message
    again = deliver(b, number, "Copper Wire", "1")
    with b.engine.connect() as conn:
        status = conn.execute(select(sales_tables.order.c.status).where(
            sales_tables.order.c.company_id == b.company,
            sales_tables.order.c.number == number)).scalar_one()
    assert status == "delivered", status
    _, recorded = returns(b, again, "Copper Wire", "1")
    assert recorded.data["number"] == "SR-2026-00002", recorded.text
    b.verify()


def test_the_journal_way_is_refused(engine):
    cid = company(engine)
    caught = refused(engine, cid, "record_journal",
                     {"lines": [{"account": "1300", "debit": "10.00"},
                                {"account": "1100", "credit": "10.00"}]})
    assert caught.code == "stock_account", caught.message


def test_a_cancelled_order_refuses_delivery_with_its_words(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    b = fresh(engine)
    number = sales_order(b, qty="4")
    note = deliver(b, number)
    returns(b, note, everything=True)
    _, cancelled = b.run("cancel_sales_order", order=number)
    assert cancelled.status == "committed", cancelled.text
    caught = refused(engine, b.company, "deliver_order",
                     {"order": number, "items": [{"item": "Copper Wire", "quantity": "1"}]})
    assert caught.code == "order_cancelled", caught.message
    assert caught.message == (f"{number} is cancelled; nothing on it can be delivered "
                              "or invoiced."), caught.message
