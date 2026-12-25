"""Undo a credit note, a discount, a write-off or a refund: the mirror of its posting, and every reader after it.

Every expected figure is worked by hand from the documents' amounts: an invoice of 5 x Filling at 100.00 is
500.00; a credit note of 2 is 200.00, of 3 is 300.00.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from erpclaw_core import db, door, ledger, setup
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.migrate import applied_revisions
from erpclaw_sales import tables as t
from erpclaw_sales.report_reads import OpenInvoicesIn, open_invoices_fn

from conftest import drop_everything, empty_books


def _play(eng, owner, action, fields, monkeypatch, day="2026-11-15"):
    """One approved card on the given business day; the tests fail otherwise."""
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _refuse(eng, owner, action, fields, monkeypatch, day="2026-11-15"):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    refused = door.act(eng, action, dict(fields), owner)
    assert refused["kind"] == "refusal", refused
    return refused


@pytest.fixture
def books(monkeypatch):
    """Made-up books with the test mark: Harbor Dental Supply in USD, Bright Dental, Filling at 100.00 (a
    service). Today is 2026-11-15."""
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _play(eng, owner, "set_up_company",
              {"name": "Harbor Dental Supply", "currency": "USD", "fiscal_year_start_month": 1,
               "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"},
              monkeypatch, "2025-01-01")
        _play(eng, owner, "add_customer", {"name": "Bright Dental"}, monkeypatch, "2025-01-01")
        _play(eng, owner, "add_item", {"name": "Filling", "price": "100.00", "unit": "each", "kind": "service"},
              monkeypatch, "2025-01-01")
        monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _invoice(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(t.invoice).where(t.invoice.c.number == number)).mappings().one())


def _state(eng, number):
    inv = _invoice(eng, number)
    return inv["outstanding"], inv["status"]


def _make_500(eng, owner, monkeypatch, day="2026-11-01"):
    _, invoice = _play(eng, owner, "create_invoice",
                       {"customer": "Bright Dental", "items": [{"item": "Filling", "quantity": "5"}]},
                       monkeypatch, day)
    return invoice["data"]["number"]


def _credit(eng, owner, number, qty, monkeypatch, day="2026-11-15"):
    _, posted = _play(eng, owner, "create_credit_note",
                      {"invoice": number, "items": [{"item": "Filling", "quantity": qty}]}, monkeypatch, day)
    return posted["data"]["number"]


def _receivable(eng, as_of=None):
    """The ledger's receivable balance (1200) for the customer: the figure the statement must close at."""
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        acc = ledger.account_by_number(ctx, "1200")
        return ledger.balance(ctx, acc["id"], as_of or ctx.today)


def _owed(eng, as_of):
    with eng.connect() as conn:
        out = open_invoices_fn(company_ctx(conn), OpenInvoicesIn(as_of=as_of))
    return sum((Decimal(r["outstanding"]) for r in out["invoices"]), Decimal(0)) + \
        sum((Decimal(r["outstanding"]) for r in out["credits"]), Decimal(0))


def _statement_closing(eng, owner, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    out = door.act(eng, "get_customer_statement", {"customer": "Bright Dental", "include_paid": True}, owner)
    return Decimal(out["data"]["closing"] if "closing" in out["data"] else out["data"]["blocks"][0]["closing"])


# 1, 6, 10 -------------------------------------------------------------------------------------------------------------

def test_a_credit_note_undone_gives_the_invoice_back_and_it_cancels(books, monkeypatch):
    eng, owner = books
    number = _make_500(eng, owner, monkeypatch)
    note = _credit(eng, owner, number, "2", monkeypatch)
    assert _state(eng, number) == (Decimal("300.00"), "submitted")
    assert _statement_closing(eng, owner, monkeypatch) == _receivable(eng) == Decimal("300.00")
    refused = _refuse(eng, owner, "cancel_invoice", {"invoice": number}, monkeypatch)
    assert refused["code"] == "has_credit_notes", refused

    card, posted = _play(eng, owner, "reverse_credit_note", {"credit_note": note}, monkeypatch)
    assert "date" in str(card), card
    assert _state(eng, number) == (Decimal("500.00"), "submitted")
    assert _statement_closing(eng, owner, monkeypatch) == _receivable(eng) == Decimal("500.00")
    again = _refuse(eng, owner, "reverse_credit_note", {"credit_note": note}, monkeypatch)
    assert again["code"] == "already_reversed", again

    # 10: the undone credit note's lines no longer count, so all 5 can be credited at a first note's amounts
    full = _credit(eng, owner, number, "5", monkeypatch)
    assert _state(eng, number) == (Decimal("0.00"), "credited")
    with eng.connect() as conn:
        assert conn.execute(select(t.credit_note.c.total).where(t.credit_note.c.number == full)).scalar_one() \
            == Decimal("500.00")
    _play(eng, owner, "reverse_credit_note", {"credit_note": full}, monkeypatch)
    assert _state(eng, number) == (Decimal("500.00"), "submitted")
    _play(eng, owner, "cancel_invoice", {"invoice": number}, monkeypatch)
    assert _state(eng, number) == (Decimal("0.00"), "cancelled")


def test_a_credit_note_undone_on_a_part_paid_invoice_leaves_it_partly_paid(books, monkeypatch):
    eng, owner = books
    number = _make_500(eng, owner, monkeypatch)
    _play(eng, owner, "record_payment", {"customer": "Bright Dental", "amount": "200.00", "invoice": number},
          monkeypatch)
    note = _credit(eng, owner, number, "3", monkeypatch)
    assert _state(eng, number) == (Decimal("0.00"), "paid")  # 200.00 kept, the rest credited
    _play(eng, owner, "reverse_credit_note", {"credit_note": note}, monkeypatch)
    assert _state(eng, number) == (Decimal("300.00"), "partly_paid")


# 2 --------------------------------------------------------------------------------------------------------------------

def test_a_discount_undone_gives_the_invoice_back(books, monkeypatch):
    eng, owner = books
    number = _make_500(eng, owner, monkeypatch)
    _play(eng, owner, "apply_invoice_discount", {"invoice": number, "amount": "50.00"}, monkeypatch)
    assert _state(eng, number) == (Decimal("450.00"), "partly_paid")
    refused = _refuse(eng, owner, "cancel_invoice", {"invoice": number}, monkeypatch)
    assert refused["code"] == "has_discounts" and refused.get("next_action", "reverse_discount") == "reverse_discount"
    _play(eng, owner, "reverse_discount", {"invoice": number}, monkeypatch)
    assert _state(eng, number) == (Decimal("500.00"), "submitted")
    _play(eng, owner, "cancel_invoice", {"invoice": number}, monkeypatch)


def test_two_discounts_ask_which_one(books, monkeypatch):
    eng, owner = books
    number = _make_500(eng, owner, monkeypatch)
    _play(eng, owner, "apply_invoice_discount", {"invoice": number, "amount": "50.00"}, monkeypatch, "2026-11-10")
    _play(eng, owner, "apply_invoice_discount", {"invoice": number, "amount": "20.00"}, monkeypatch, "2026-11-12")
    assert _state(eng, number) == (Decimal("430.00"), "partly_paid")
    refused = _refuse(eng, owner, "reverse_discount", {"invoice": number}, monkeypatch)
    assert refused["code"] == "discount_ambiguous", refused
    assert "50.00 USD of 10 Nov 2026" in refused["text"] and "20.00 USD of 12 Nov 2026" in refused["text"]
    _play(eng, owner, "reverse_discount", {"invoice": number, "which": 2}, monkeypatch)
    assert _state(eng, number) == (Decimal("450.00"), "partly_paid")
    _play(eng, owner, "reverse_discount", {"invoice": number}, monkeypatch)
    assert _state(eng, number) == (Decimal("500.00"), "submitted")


def test_a_part_write_off_undone_gives_the_invoice_back(books, monkeypatch):
    eng, owner = books
    number = _make_500(eng, owner, monkeypatch)
    _play(eng, owner, "write_off_invoice", {"invoice": number, "amount": "100.00"}, monkeypatch)
    assert _state(eng, number) == (Decimal("400.00"), "partly_paid")
    refused = _refuse(eng, owner, "cancel_invoice", {"invoice": number}, monkeypatch)
    assert refused["code"] == "has_writeoffs", refused
    _play(eng, owner, "reverse_write_off", {"invoice": number}, monkeypatch)
    assert _state(eng, number) == (Decimal("500.00"), "submitted")
    assert _statement_closing(eng, owner, monkeypatch) == _receivable(eng) == Decimal("500.00")
    _play(eng, owner, "cancel_invoice", {"invoice": number}, monkeypatch)


# 3 --------------------------------------------------------------------------------------------------------------------

def test_a_full_write_off_undone_makes_the_invoice_owed_again(books, monkeypatch):
    eng, owner = books
    number = _make_500(eng, owner, monkeypatch)
    _play(eng, owner, "write_off_invoice", {"invoice": number}, monkeypatch)
    assert _state(eng, number) == (Decimal("0.00"), "written_off")
    _play(eng, owner, "reverse_write_off", {"invoice": number}, monkeypatch)
    assert _state(eng, number) == (Decimal("500.00"), "submitted")


def test_a_write_off_after_a_payment_undone_leaves_it_partly_paid(books, monkeypatch):
    eng, owner = books
    number = _make_500(eng, owner, monkeypatch)
    _play(eng, owner, "record_payment", {"customer": "Bright Dental", "amount": "200.00", "invoice": number},
          monkeypatch)
    _play(eng, owner, "write_off_invoice", {"invoice": number}, monkeypatch)
    assert _state(eng, number) == (Decimal("0.00"), "written_off")
    _play(eng, owner, "reverse_write_off", {"invoice": number}, monkeypatch)
    assert _state(eng, number) == (Decimal("300.00"), "partly_paid")


# 4 --------------------------------------------------------------------------------------------------------------------

def _payment(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(t.payment).where(t.payment.c.number == number)).mappings().one())


def test_a_refund_undone_gives_each_payment_its_credit_back(books, monkeypatch):
    eng, owner = books
    _, paid = _play(eng, owner, "record_payment", {"customer": "Bright Dental", "amount": "300.00"}, monkeypatch)
    pay = paid["data"]["number"]
    _, refunded = _play(eng, owner, "refund_customer", {"customer": "Bright Dental", "amount": "120.00"},
                        monkeypatch)
    assert _payment(eng, pay)["unallocated"] == Decimal("180.00")
    _play(eng, owner, "reverse_refund", {"refund": refunded["data"]["number"]}, monkeypatch)
    assert _payment(eng, pay)["unallocated"] == Decimal("300.00")
    assert _owed(eng, date(2026, 11, 15)) == Decimal("-300.00")
    assert _statement_closing(eng, owner, monkeypatch) == _receivable(eng) == Decimal("-300.00")
    again = _refuse(eng, owner, "reverse_refund", {"refund": refunded["data"]["number"]}, monkeypatch)
    assert again["code"] == "already_reversed", again


def test_a_refund_of_a_reversed_payment_can_be_undone(books, monkeypatch):
    eng, owner = books
    _, paid = _play(eng, owner, "record_payment", {"customer": "Bright Dental", "amount": "300.00"}, monkeypatch)
    pay = paid["data"]["number"]
    _, refunded = _play(eng, owner, "refund_customer", {"customer": "Bright Dental", "amount": "120.00"},
                        monkeypatch)
    _play(eng, owner, "reverse_payment", {"payment": pay}, monkeypatch)
    assert _receivable(eng) == Decimal("120.00")
    _play(eng, owner, "reverse_refund", {"refund": refunded["data"]["number"]}, monkeypatch)
    # nothing holds the credit, and nothing must: the ledger and the list agree without a write on the payment
    assert (_payment(eng, pay)["status"], _payment(eng, pay)["unallocated"]) == ("cancelled", Decimal("180.00"))
    assert _statement_closing(eng, owner, monkeypatch) == _receivable(eng) == Decimal("0.00")


# 5 --------------------------------------------------------------------------------------------------------------------

def test_open_amount_counts_a_document_until_its_reversal_date(books, monkeypatch):
    eng, owner = books
    number = _make_500(eng, owner, monkeypatch)
    note = _credit(eng, owner, number, "2", monkeypatch, "2026-11-05")
    _play(eng, owner, "reverse_credit_note", {"credit_note": note, "date": "2026-11-10"}, monkeypatch)
    assert _owed(eng, date(2026, 11, 9)) == Decimal("300.00")
    assert _owed(eng, date(2026, 11, 10)) == Decimal("500.00")
    assert _owed(eng, date(2026, 11, 15)) == Decimal("500.00")
    # the credit note counts minus in its own period and back in the reversal's; both in one period: neither
    def income(start, end):
        out = door.act(eng, "get_report", {"report": "income_by_customer",
                                           "period": {"kind": "from_to", "start": start, "end": end}}, owner)
        assert out["kind"] == "read", out
        return out["data"]["rows"]

    early = income("2026-11-01", "2026-11-07")
    late = income("2026-11-08", "2026-11-30")
    both = income("2026-11-01", "2026-11-30")
    def shown(rows):
        return [(r["invoiced"], r["credit_notes"], r["net"]) for r in rows]

    assert shown(early) == [("500.00", "200.00", "300.00")]
    assert shown(late) == [("0", "-200.00", "200.00")]
    assert shown(both) == [("500.00", "0.00", "500.00")]


def test_a_reversal_is_never_before_its_document(books, monkeypatch):
    eng, owner = books
    number = _make_500(eng, owner, monkeypatch)
    note = _credit(eng, owner, number, "2", monkeypatch, "2026-11-05")
    refused = _refuse(eng, owner, "reverse_credit_note", {"credit_note": note, "date": "2026-11-04"}, monkeypatch)
    assert refused["code"] == "reversal_before_original", refused



# 7 --------------------------------------------------------------------------------------------------------------------

def _collected(eng, owner, start, end):
    out = door.act(eng, "get_report", {"report": "sales_tax",
                                       "period": {"kind": "from_to", "start": start, "end": end}}, owner)
    assert out["kind"] == "read", out
    return next(r for r in out["data"]["rows"] if r["tax"] == "VAT10")["collected"]


def test_a_taxed_credit_note_undone_brings_its_tax_back_on_the_reversal_date(books, monkeypatch):
    """7: a credit note of 100.00 plus 10.00 tax in October, undone on 10 Nov: November's collected tax rises
    by 10.00 and October's stays as it was."""
    eng, owner = books
    _play(eng, owner, "add_tax_rate", {"name": "VAT10", "kind": "sale", "rate": "10"}, monkeypatch, "2026-10-01")
    _, posted = _play(eng, owner, "create_invoice", {
        "customer": "Bright Dental", "items": [{"item": "Filling", "quantity": "1", "taxes": ["VAT10"]}]},
        monkeypatch, "2026-10-05")
    number = posted["data"]["number"]
    note = _credit(eng, owner, number, "1", monkeypatch, "2026-10-20")
    with eng.connect() as conn:
        assert conn.execute(select(t.credit_note.c.total).where(t.credit_note.c.number == note)).scalar_one() \
            == Decimal("110.00")
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    assert _collected(eng, owner, "2026-10-01", "2026-10-31") == "0.00"
    assert _collected(eng, owner, "2026-11-01", "2026-11-30") == "0.00"
    _play(eng, owner, "reverse_credit_note", {"credit_note": note, "date": "2026-11-10"}, monkeypatch)
    assert _collected(eng, owner, "2026-10-01", "2026-10-31") == "0.00"
    assert _collected(eng, owner, "2026-11-01", "2026-11-30") == "10.00"
    assert _state(eng, number) == (Decimal("110.00"), "submitted")

# 8 --------------------------------------------------------------------------------------------------------------------

def test_a_credit_note_whose_line_was_moved_is_refused_naming_the_journal(books, monkeypatch):
    eng, owner = books
    number = _make_500(eng, owner, monkeypatch)
    note = _credit(eng, owner, number, "2", monkeypatch)
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        cid = conn.execute(select(t.credit_note.c.id).where(t.credit_note.c.number == note)).scalar_one()
        posting = ledger.posting_for_voucher(ctx, "sales_credit_note", cid)
        line = conn.execute(select(m.ledger_entry.c.line_no, m.account.c.number).join(
            m.account, m.account.c.id == m.ledger_entry.c.account_id).where(
            m.ledger_entry.c.posting_id == posting["id"], m.ledger_entry.c.party_id.is_(None)).order_by(
            m.ledger_entry.c.line_no)).first()
        other = conn.execute(select(m.account.c.number).where(
            m.account.c.company_id == ctx.company_id, m.account.c.root_type == "income",
            m.account.c.is_group.is_(False), m.account.c.number != line.number).order_by(m.account.c.number)).first()
    _, moved = _play(eng, owner, "recategorize_transaction",
                     {"voucher": note, "line": line.line_no, "account": other.number}, monkeypatch)
    journal = moved["data"]["number"]
    refused = _refuse(eng, owner, "reverse_credit_note", {"credit_note": note}, monkeypatch)
    assert refused["code"] == "moved_by_journal", refused
    assert journal in refused["text"], refused["text"]


# 9 --------------------------------------------------------------------------------------------------------------------

@pytest.mark.postgres_only("database triggers")
def test_the_database_refuses_a_raise_of_unallocated_with_no_refund_reversal(books, monkeypatch):
    eng, owner = books
    _, paid = _play(eng, owner, "record_payment", {"customer": "Bright Dental", "amount": "300.00"}, monkeypatch)
    _play(eng, owner, "refund_customer", {"customer": "Bright Dental", "amount": "120.00"}, monkeypatch)
    pay = _payment(eng, paid["data"]["number"])
    with pytest.raises(DBAPIError) as e:
        with eng.begin() as conn:
            conn.execute(text("UPDATE sales_payment SET unallocated = '300.00' WHERE id = :id"), {"id": pay["id"]})
    assert "it only goes down and never below zero" in str(e.value)
    assert _payment(eng, paid["data"]["number"])["unallocated"] == Decimal("180.00")


@pytest.mark.postgres_only("database triggers")
def test_the_database_refuses_a_written_off_invoice_back_with_no_write_off_reversal(books, monkeypatch):
    eng, owner = books
    number = _make_500(eng, owner, monkeypatch)
    _play(eng, owner, "write_off_invoice", {"invoice": number}, monkeypatch)
    inv = _invoice(eng, number)
    with pytest.raises(DBAPIError):
        with eng.begin() as conn:
            conn.execute(text("UPDATE sales_invoice SET status = 'submitted' WHERE id = :id"), {"id": inv["id"]})
    assert _state(eng, number) == (Decimal("0.00"), "written_off")


# The receivable backstop ---------------------------------------------------------------------------------------------

@pytest.mark.postgres_only("database triggers")
def test_the_receivable_backstop_still_admits_a_revaluation(books, monkeypatch, tmp_path):
    """The new revision restates the database's receivable backstop: it keeps every type the earlier statement
    admitted, the exchange revaluation's two among them, and adds the four reversals. A euro invoice of 400.00
    at 1.08 is 432.00 in the books; at the closing rate of 1.09 it is 436.00, so the run posts 4.00 on the
    receivable with the customer on 30 Nov and the mirror on 1 Dec."""
    eng, owner = books
    replay = tmp_path / "replay_empty" / "api.frankfurter.dev"
    replay.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay_empty"))
    with eng.connect() as conn:
        # sales_0022 or a later sales revision is the head (the table holds each branch's head only)
        assert any(r.startswith("sales_") and r >= "sales_0022" for r in applied_revisions(conn))
        source = conn.execute(text("SELECT prosrc FROM pg_proc WHERE proname = 'erpclaw_receivable_source'")
                              ).scalar_one()
    for voucher_type in ("currency_revaluation", "currency_revaluation_undo", "sales_credit_note:reversal",
                         "sales_discount:reversal", "sales_write_off:reversal", "sales_refund:reversal"):
        assert f"'{voucher_type}'" in source, voucher_type
    for rate, day in (("1.08", "2026-11-05"), ("1.09", "2026-11-20")):
        _play(eng, owner, "set_exchange_rate", {"currency": "EUR", "rate": rate, "date": day}, monkeypatch,
              "2026-11-25")
    _play(eng, owner, "create_invoice", {"customer": "Bright Dental", "currency": "EUR",
                                         "items": [{"item": "Filling", "quantity": "4", "rate": "100.00"}]},
          monkeypatch, "2026-11-10")
    _play(eng, owner, "revalue_open_balances", {"as_of": "2026-11-30"}, monkeypatch, "2026-12-10")
    e, p, a = m.ledger_entry, m.posting, m.account
    with eng.connect() as conn:
        rows = conn.execute(select(p.c.voucher_type, p.c.posting_date, e.c.functional_debit, e.c.functional_credit,
                                   m.party.c.name).select_from(
            e.join(p, p.c.id == e.c.posting_id).join(a, a.c.id == e.c.account_id).join(
                m.party, m.party.c.id == e.c.party_id)).where(
            a.c.number == "1200", p.c.voucher_type.in_(["currency_revaluation", "currency_revaluation_undo"])
        ).order_by(p.c.seq, e.c.line_no)).all()
    assert [(r[0], r[1].isoformat(), r[2], r[3], r[4]) for r in rows] == [
        ("currency_revaluation", "2026-11-30", Decimal("4.00"), Decimal("0.00"), "Bright Dental"),
        ("currency_revaluation_undo", "2026-12-01", Decimal("0.00"), Decimal("4.00"), "Bright Dental")]
