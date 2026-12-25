"""A posting finds its document number, and a number finds its posting.

Every plugin that posts registers the same read service, `voucher_numbers`:
the number of a posting, and the posting of a number. The transactions plugin
(`resolve_posting`, the list, the card) and the general ledger ask the
registry, never another plugin. Made-up books only, through door.act and
call_service.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import accounts, db, door
from erpclaw_core import masters
from erpclaw_core import models as m
from erpclaw_core import setup
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import call_service, disable_plugin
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
            accounts.create_account(ctx, number="6030", name="Stationery", root="expense",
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


def _service(eng, plugin, args):
    """One plugin's number lookup, through the registry as the reports plugin calls it."""
    with eng.connect() as conn:
        return call_service(company_ctx(conn), "reports", f"{plugin}.voucher_numbers", args)


def _voucher_id(eng, voucher_type):
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        return ctx.conn.execute(select(m.posting.c.voucher_id).where(
            m.posting.c.company_id == ctx.company_id,
            m.posting.c.voucher_type == voucher_type)).scalar_one()


def _invoice(eng, customer="Hooli"):
    return _post(eng, "create_invoice",
                 {"customer": customer, "items": [{"item": "Service", "quantity": "1"}]})["data"]["number"]


def _stock_empty(eng):
    """A warehouse and a stock item with no movements yet, for opening stock."""
    from erpclaw_stock import service as stock

    with eng.begin() as conn:
        ctx = company_ctx(conn)
        warehouse = stock.create_warehouse(ctx, "Main Store", default=True)
        item = masters.create_item(ctx, "Copper Wire", Decimal("20.00"))
        stock.make_stock_item(ctx, item, "moving_average")
        return warehouse, item


def _stock_ready(eng):
    """A warehouse and a stocked item, as the sales scenarios set them up."""
    from erpclaw_core.common import new_id
    from erpclaw_stock import service as stock
    from erpclaw_stock.service import Trusted

    warehouse, item = _stock_empty(eng)
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        trusted = Trusted("the voucher-numbers test's starting stock")
        stock.receive(ctx, f"pr-{new_id()[:8]}", item, warehouse, "10", "20.00",
                      date(2026, 10, 1), trusted=trusted)
        trusted.verify(ctx)


# --- sales: every numbered document, both ways --------------------------------


def test_sales_invoice_number_both_ways_and_resolve_posting(books):
    inv = _invoice(books)
    pid = _voucher_id(books, "sales_invoice")
    assert pid != inv  # the posting carries the internal id, not the number
    out = _service(books, "sales", {"pairs": [{"voucher_type": "sales_invoice", "voucher_id": pid}]})
    assert out["numbers"] == [{"voucher_type": "sales_invoice", "voucher_id": pid, "number": inv}]
    out = _service(books, "sales", {"number": inv})
    assert out["posting"] == {"voucher_type": "sales_invoice", "voucher_id": pid}
    with books.connect() as conn:
        assert resolve_posting(company_ctx(conn), inv)["voucher_id"] == pid


def test_sales_payment_number_both_ways(books):
    inv = _invoice(books)
    pay = _post(books, "record_payment",
                {"customer": "Hooli", "amount": "50.00", "invoice": inv})["data"]["number"]
    pid = _voucher_id(books, "sales_payment")
    out = _service(books, "sales", {"pairs": [{"voucher_type": "sales_payment", "voucher_id": pid}]})
    assert out["numbers"] == [{"voucher_type": "sales_payment", "voucher_id": pid, "number": pay}]
    out = _service(books, "sales", {"number": pay})
    assert out["posting"] == {"voucher_type": "sales_payment", "voucher_id": pid}


def test_sales_credit_note_number_both_ways(books):
    inv = _invoice(books)
    note = _post(books, "create_credit_note", {"invoice": inv, "everything": True})["data"]["number"]
    pid = _voucher_id(books, "sales_credit_note")
    out = _service(books, "sales", {"pairs": [{"voucher_type": "sales_credit_note", "voucher_id": pid}]})
    assert out["numbers"] == [{"voucher_type": "sales_credit_note", "voucher_id": pid, "number": note}]
    out = _service(books, "sales", {"number": note})
    assert out["posting"] == {"voucher_type": "sales_credit_note", "voucher_id": pid}


def test_sales_refund_number_both_ways(books):
    _post(books, "record_payment", {"customer": "Hooli", "amount": "50.00"})
    ref = _post(books, "refund_customer", {"customer": "Hooli", "amount": "50.00"})["data"]["number"]
    pid = _voucher_id(books, "sales_refund")
    out = _service(books, "sales", {"pairs": [{"voucher_type": "sales_refund", "voucher_id": pid}]})
    assert out["numbers"] == [{"voucher_type": "sales_refund", "voucher_id": pid, "number": ref}]
    out = _service(books, "sales", {"number": ref})
    assert out["posting"] == {"voucher_type": "sales_refund", "voucher_id": pid}


def test_sales_delivery_number_both_ways(books):
    _stock_ready(books)
    order = _post(books, "create_sales_order",
                  {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "5"}],
                   "delivery_date": "2026-11-30"})["data"]["number"]
    note = _post(books, "deliver_order", {"order": order})["data"]["number"]
    pid = _voucher_id(books, "sales_delivery")
    out = _service(books, "sales", {"pairs": [{"voucher_type": "sales_delivery", "voucher_id": pid}]})
    assert out["numbers"] == [{"voucher_type": "sales_delivery", "voucher_id": pid, "number": note}]
    out = _service(books, "sales", {"number": note})
    assert out["posting"] == {"voucher_type": "sales_delivery", "voucher_id": pid}


def test_sales_discount_and_write_off_have_no_numbers(books):
    inv = _invoice(books)
    _post(books, "apply_invoice_discount", {"invoice": inv, "amount": "10.00"})
    _post(books, "write_off_invoice", {"invoice": inv, "amount": "5.00"})
    did = _voucher_id(books, "sales_discount")
    wid = _voucher_id(books, "sales_write_off")
    out = _service(books, "sales", {"pairs": [{"voucher_type": "sales_discount", "voucher_id": did},
                                              {"voucher_type": "sales_write_off", "voucher_id": wid}]})
    assert out["numbers"] == []


# --- purchases, stock, expenses -------------------------------------------------


def test_purchase_bill_number_both_ways_and_ledger_shows_it(books):
    bill = _post(books, "record_bill",
                 {"supplier": "Copperline Metals",
                  "lines": [{"account": "6100", "amount": "250.00"}]})["data"]["number"]
    pid = _voucher_id(books, "supplier_bill")
    out = _service(books, "purchases", {"pairs": [{"voucher_type": "supplier_bill", "voucher_id": pid}]})
    assert out["numbers"] == [{"voucher_type": "supplier_bill", "voucher_id": pid, "number": bill}]
    out = _service(books, "purchases", {"number": bill})
    assert out["posting"] == {"voucher_type": "supplier_bill", "voucher_id": pid}
    with books.connect() as conn:
        assert resolve_posting(company_ctx(conn), bill)["voucher_id"] == pid
    ledger = _read(books, "get_report", {"report": "general_ledger", "account": "2100",
                                         "period": {"kind": "year", "year": 2026}})
    assert [ln["voucher"] for ln in ledger["data"]["lines"]] == [bill]


def test_stock_opening_number_both_ways(books):
    _stock_empty(books)
    done = _post(books, "record_opening_stock",
                 {"lines": [{"item": "Copper Wire", "warehouse": "Main Store",
                             "quantity": "2", "rate": "20.00"}]})
    number = done["data"]["number"]
    pid = _voucher_id(books, "stock_opening")
    out = _service(books, "stock", {"pairs": [{"voucher_type": "stock_opening", "voucher_id": pid}]})
    assert out["numbers"] == [{"voucher_type": "stock_opening", "voucher_id": pid, "number": number}]
    out = _service(books, "stock", {"number": number})
    assert out["posting"] == {"voucher_type": "stock_opening", "voucher_id": pid}
    with books.connect() as conn:
        assert resolve_posting(company_ctx(conn), number)["voucher_id"] == pid


def test_expense_number_both_ways_and_card_shows_it(books):
    number = _post(books, "record_expense", {"amount": "45.00", "account": "6020"})["data"]["number"]
    pid = _voucher_id(books, "supplier_expense")
    out = _service(books, "expenses", {"pairs": [{"voucher_type": "supplier_expense", "voucher_id": pid}]})
    assert out["numbers"] == [{"voucher_type": "supplier_expense", "voucher_id": pid, "number": number}]
    out = _service(books, "expenses", {"number": number})
    assert out["posting"] == {"voucher_type": "supplier_expense", "voucher_id": pid}
    card = door.act(books, "recategorize_transaction",
                    {"voucher": number, "line": 1, "account": "6030"}, door.person(books))
    assert card["kind"] == "card", card
    assert card["rows"][1] == {"label": "Voucher", "value": number, "amounts": []}


# --- journal, transfer, tax, transactions: the posting carries its number ------


def test_journal_posting_of_number_and_silent_pairs(books):
    number = _post(books, "record_journal",
                   {"date": "2026-10-10",
                    "lines": [{"account": "6020", "debit": "45.00"},
                             {"account": "1100", "credit": "45.00"}]})["data"]["number"]
    assert _voucher_id(books, "journal") == number
    out = _service(books, "journal", {"number": number})
    assert out["posting"] == {"voucher_type": "journal", "voucher_id": number}
    out = _service(books, "journal", {"pairs": [{"voucher_type": "journal", "voucher_id": number}]})
    assert out["numbers"] == []
    out = _service(books, "transactions", {"number": number})
    assert out["posting"] == {"voucher_type": "journal", "voucher_id": number}


def test_transfer_posting_of_number_and_ledger_keeps_type_prefix(books):
    with books.begin() as conn:
        accounts.create_account(company_ctx(conn), number="1110", name="Cash", root="asset",
                                parent="1000", account_type="bank")
    number = _post(books, "record_transfer",
                   {"source": "1100", "destination": "1110", "amount": "100.00"})["data"]["number"]
    out = _service(books, "transfer", {"number": number})
    assert out["posting"] == {"voucher_type": "transfer", "voucher_id": number}
    out = _service(books, "transfer", {"pairs": [{"voucher_type": "transfer", "voucher_id": number}]})
    assert out["numbers"] == []
    ledger = _read(books, "get_report", {"report": "general_ledger", "account": "1100",
                                         "period": {"kind": "year", "year": 2026}})
    assert [ln["voucher"] for ln in ledger["data"]["lines"]] == [number]


def test_tax_payment_posting_of_number_and_silent_pairs(books):
    _post(books, "add_tax_rate", {"name": "VAT", "rate": "6"})
    number = _post(books, "record_tax_payment", {"tax": "VAT", "amount": "50.00"})["data"]["number"]
    out = _service(books, "tax", {"number": number})
    assert out["posting"] == {"voucher_type": "tax_payment", "voucher_id": number}
    out = _service(books, "tax", {"pairs": [{"voucher_type": "tax_payment", "voucher_id": number}]})
    assert out["numbers"] == []


# --- the lookups stay silent ----------------------------------------------------


def test_unknown_numbers_and_pairs_stay_silent(books):
    _invoice(books)
    for plugin in ("sales", "purchases", "stock", "expenses",
                   "journal", "tax", "transfer", "transactions"):
        out = _service(books, plugin, {"number": "ZZ-2026-00001"})
        assert out["posting"] is None, plugin
    out = _service(books, "sales", {"pairs": [{"voucher_type": "sales_invoice",
                                               "voucher_id": "00000000-0000-0000-0000-000000000000"}]})
    assert out["numbers"] == []
    # A pair of the wrong type is not answered, even with a real id.
    pid = _voucher_id(books, "sales_invoice")
    out = _service(books, "purchases", {"pairs": [{"voucher_type": "supplier_bill", "voucher_id": pid}]})
    assert out["numbers"] == []


# --- the consumers ---------------------------------------------------------------


def test_resolve_posting_finds_invoice_then_control_account(books):
    inv = _invoice(books)
    out = door.act(books, "recategorize_transaction",
                   {"voucher": inv, "line": 1, "account": "6030"}, door.person(books))
    assert out["kind"] == "refusal", out
    assert out["code"] == "control_account"
    assert out["text"] == "What Hooli owes changes only through that invoice; ask to fix that document."


def test_general_ledger_shows_the_invoice_number(books):
    inv = _invoice(books)
    ledger = _read(books, "get_report", {"report": "general_ledger", "account": "1200",
                                         "period": {"kind": "year", "year": 2026}})
    assert [ln["voucher"] for ln in ledger["data"]["lines"]] == [inv]


def test_list_transactions_shows_the_document_number(books):
    inv = _invoice(books)
    listed = _read(books, "list_transactions", {"account": "1200",
                                                "period": {"kind": "year", "year": 2026}})
    assert [row["voucher"] for row in listed["data"]["rows"]] == [inv]
    assert inv in listed["text"]


def test_switched_off_plugin_falls_back_and_says_so_once(books):
    number = _post(books, "record_expense", {"amount": "45.00", "account": "6020"})["data"]["number"]
    pid = _voucher_id(books, "supplier_expense")
    with books.begin() as conn:
        disable_plugin(conn, "expenses")
    ledger = _read(books, "get_report", {"report": "general_ledger", "account": "6020",
                                         "period": {"kind": "year", "year": 2026}})
    assert [ln["voucher"] for ln in ledger["data"]["lines"]] == [f"supplier_expense {pid[:8]}"]
    assert ledger["text"].count("Document numbers are not shown") == 1
    assert "expenses" in ledger["text"]
    out = door.act(books, "recategorize_transaction",
                   {"voucher": number, "line": 1, "account": "6030"}, door.person(books))
    assert (out["kind"], out.get("code")) == ("refusal", "voucher_unknown"), out


def test_the_undo_type_of_a_listed_type_goes_to_the_same_owner(books):
    """Each type that a manifest lists also asks its owner for the type with ":reversal": the undo of a
    freight and the undo of a service visit are numbered, and a type that no manifest lists is not."""
    from erpclaw_core.document_numbers import _owners
    owners = _owners("transactions")
    assert owners["stock_landed_cost:reversal"] == owners["stock_landed_cost"] == "stock.voucher_numbers"
    assert "maint_visit_issue:reversal" in owners
    assert owners["maint_visit_issue:reversal"] == owners["maint_visit_issue"]
    assert "no_such_type:reversal" not in owners
