"""Each asked pair's document number through the caller's declared lookups.

The core's own pairs through the core's lookup, the rest fanned out by
owning plugin through the registry: a switched-off plugin's pairs stay
out, and so does anything no lookup answers. Made-up books only,
through door.act.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import accounts, db, door
from erpclaw_core import masters
from erpclaw_core import models as m
from erpclaw_core import setup
from erpclaw_core.common import company_ctx
from erpclaw_core.document_numbers import numbers_for
from erpclaw_core.plugins import disable_plugin

CALLER = "transactions"


@pytest.fixture
def books():
    eng = empty_books()
    try:
        setup.create_company(eng, "Acme Test Co")
        db.mark_demo(eng, db.EVAL_MARK)
        with eng.begin() as conn:
            ctx = company_ctx(conn)
            accounts.create_account(ctx, number="6020", name="Travel", root="expense",
                                    parent="6000", account_type=None)
            masters.create_party(ctx, "customer", "Hooli")
            masters.create_party(ctx, "supplier", "Copperline Metals")
            masters.create_item(ctx, "Service", Decimal("100.00"))
        assert door.books_marked(eng) is True
        yield eng
    finally:
        drop_everything(eng)
        eng.dispose()


def _post(eng, action, fields):
    owner = door.person(eng)
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    done = door.approve(eng, card["card_id"], card["digest"], owner)
    assert done["kind"] == "posted", done
    return done


def _voucher_id(eng, voucher_type):
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        return ctx.conn.execute(select(m.posting.c.voucher_id).where(
            m.posting.c.company_id == ctx.company_id,
            m.posting.c.voucher_type == voucher_type)).scalar_one()


def _numbers(eng, pairs, caller=CALLER):
    with eng.connect() as conn:
        return numbers_for(company_ctx(conn), caller, pairs)


def _invoice(eng):
    return _post(eng, "create_invoice",
                 {"customer": "Hooli", "items": [{"item": "Service", "quantity": "1"}]})["data"]["number"]


def test_pairs_fan_out_to_their_owning_plugins(books):
    inv = _invoice(books)
    bill = _post(books, "record_bill",
                 {"supplier": "Copperline Metals",
                  "lines": [{"account": "6100", "amount": "250.00"}]})["data"]["number"]
    invoice_id = _voucher_id(books, "sales_invoice")
    bill_id = _voucher_id(books, "supplier_bill")
    assert _numbers(books, {("sales_invoice", invoice_id), ("supplier_bill", bill_id)}) == {
        ("sales_invoice", invoice_id): inv, ("supplier_bill", bill_id): bill}


def test_core_pairs_answer_beside_plugin_pairs(books):
    inv = _invoice(books)
    _post(books, "record_bill",
          {"supplier": "Copperline Metals",
           "lines": [{"account": "6100", "amount": "250.00"}]})
    pay = _post(books, "pay_supplier",
                {"supplier": "Copperline Metals", "amount": "250.00"})["data"]["number"]
    invoice_id = _voucher_id(books, "sales_invoice")
    pay_id = _voucher_id(books, "supplier_payment")
    assert _numbers(books, {("sales_invoice", invoice_id), ("supplier_payment", pay_id)}) == {
        ("sales_invoice", invoice_id): inv, ("supplier_payment", pay_id): pay}


def test_empty_ask_answers_empty(books):
    _invoice(books)
    assert _numbers(books, set()) == {}


def test_unanswered_pairs_stay_out(books):
    inv = _invoice(books)
    invoice_id = _voucher_id(books, "sales_invoice")
    missing = "00000000-0000-0000-0000-000000000000"
    assert _numbers(books, {("sales_invoice", invoice_id), ("sales_invoice", missing),
                            ("no_such_type", invoice_id)}) == {("sales_invoice", invoice_id): inv}


def test_a_pair_whose_plugin_is_off_stays_out(books):
    inv = _invoice(books)
    number = _post(books, "record_expense", {"amount": "45.00", "account": "6020"})["data"]["number"]
    invoice_id = _voucher_id(books, "sales_invoice")
    expense_id = _voucher_id(books, "supplier_expense")
    assert _numbers(books, {("supplier_expense", expense_id)}) == {
        ("supplier_expense", expense_id): number}
    with books.begin() as conn:
        disable_plugin(conn, "expenses")
    assert _numbers(books, {("sales_invoice", invoice_id),
                            ("supplier_expense", expense_id)}) == {("sales_invoice", invoice_id): inv}
