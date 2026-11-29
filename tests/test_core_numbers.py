"""The core's supplier payments and opening positions have number lookups.

Every plugin has a `voucher_numbers` read service; the core's own
voucher types had none, and the general ledger cut every unknown voucher to
its type plus 8 characters. Now `resolve_posting`, `list_transactions` and
the general ledger name SPAY and OP vouchers by their numbers, and journal,
transfer and tax payment vouchers by their whole numbers. Made-up books only,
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
from erpclaw_transactions.listing import resolve_posting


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
            accounts.create_account(ctx, number="6030", name="Office Supplies", root="expense",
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


def _read(eng, action, fields):
    out = door.act(eng, action, fields, door.person(eng))
    assert out["kind"] == "read", out
    return out


def _voucher_id(eng, voucher_type):
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        return ctx.conn.execute(select(m.posting.c.voucher_id).where(
            m.posting.c.company_id == ctx.company_id,
            m.posting.c.voucher_type == voucher_type)).scalar_one()


def test_supplier_payment_found_by_spay_number_and_shown_everywhere(books):
    _post(books, "record_bill",
          {"supplier": "Copperline Metals",
           "lines": [{"account": "6100", "amount": "250.00"}]})
    pay = _post(books, "pay_supplier",
                {"supplier": "Copperline Metals", "amount": "250.00"})["data"]["number"]
    pid = _voucher_id(books, "supplier_payment")
    assert pid != pay  # the posting carries the internal id, not the number
    with books.connect() as conn:
        found = resolve_posting(company_ctx(conn), pay)
        assert (found["voucher_type"], found["voucher_id"]) == ("supplier_payment", pid)
    listed = _read(books, "list_transactions", {"account": "1100",
                                               "period": {"kind": "year", "year": 2026}})
    assert [row["voucher"] for row in listed["data"]["rows"]] == [pay]
    assert pay in listed["text"]
    ledger = _read(books, "get_report", {"report": "general_ledger", "account": "1100",
                                        "period": {"kind": "year", "year": 2026}})
    assert [ln["voucher"] for ln in ledger["data"]["lines"]] == [pay]


def test_opening_position_found_by_op_number_and_shown_everywhere(books):
    done = _post(books, "record_opening_position",
                 {"bank_lines": [{"account": "Bank", "amount": "5000.00"}]})
    number = done["data"]["number"]
    vid = _voucher_id(books, "opening")
    assert vid != number  # the posting carries the internal id; the number is its memo
    assert done["data"]["voucher_id"] == vid
    with books.connect() as conn:
        found = resolve_posting(company_ctx(conn), number)
        assert (found["voucher_type"], found["voucher_id"]) == ("opening", vid)
    listed = _read(books, "list_transactions", {"account": "1100",
                                               "period": {"kind": "year", "year": 2025}})
    assert [row["voucher"] for row in listed["data"]["rows"]] == [number]
    assert number in listed["text"]
    ledger = _read(books, "get_report", {"report": "general_ledger", "account": "1100",
                                        "period": {"kind": "year", "year": 2025}})
    assert [ln["voucher"] for ln in ledger["data"]["lines"]] == [number]


def test_ledger_shows_whole_journal_transfer_and_tax_numbers(books):
    journal = _post(books, "record_journal",
                    {"date": "2026-10-10",
                     "lines": [{"account": "6020", "debit": "45.00"},
                              {"account": "1100", "credit": "45.00"}]})["data"]["number"]
    with books.begin() as conn:
        accounts.create_account(company_ctx(conn), number="1110", name="Cash", root="asset",
                                parent="1000", account_type="bank")
    transfer = _post(books, "record_transfer",
                     {"source": "1100", "destination": "1110",
                      "amount": "100.00"})["data"]["number"]
    tax_account = _post(books, "add_tax_rate", {"name": "VAT", "rate": "6"})["data"]["account"]
    tax = _post(books, "record_tax_payment",
                {"tax": "VAT", "amount": "50.00", "account": "1100"})["data"]["number"]
    assert len(journal) > 8 and len(transfer) > 8 and len(tax) > 8
    for account, number in (("6020", journal), ("1110", transfer), (tax_account, tax)):
        ledger = _read(books, "get_report", {"report": "general_ledger", "account": account,
                                            "period": {"kind": "year", "year": 2026}})
        assert [ln["voucher"] for ln in ledger["data"]["lines"]] == [number]


def test_ledger_cuts_an_internal_id_to_type_and_first_8(books):
    inv = _post(books, "create_invoice",
                {"customer": "Hooli",
                 "items": [{"item": "Service", "quantity": "1"}]})["data"]["number"]
    _post(books, "apply_invoice_discount", {"invoice": inv, "amount": "10.00"})
    did = _voucher_id(books, "sales_discount")
    ledger = _read(books, "get_report", {"report": "general_ledger", "account": "4120",
                                        "period": {"kind": "year", "year": 2026}})
    assert [ln["voucher"] for ln in ledger["data"]["lines"]] == [f"sales_discount {did[:8]}"]
