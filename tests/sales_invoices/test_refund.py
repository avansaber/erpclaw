"""Send money back to a customer from unallocated credit, through the door.

An overpayment leaves credit on the customer's submitted payments. A refund
posts Dr 1200 against Cr bank and consumes that credit oldest first; the
consumed sum equals the refund.
"""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import db, door, ledger, setup
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_sales import tables as t

from conftest import drop_everything, empty_books


def _play(eng, owner, action, fields, monkeypatch, day="2026-11-15"):
    """One approved card on the given business day; the tests fail otherwise."""
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _refuse(eng, owner, action, fields):
    refused = door.act(eng, action, dict(fields), owner)
    assert refused["kind"] == "refusal", refused
    return refused


@pytest.fixture
def books(monkeypatch):
    """Made-up books with the test mark: Harbor Dental Supply in USD, Bright
    Dental, Cleaning at 90.00 and Filling at 100.00 (services). Today is
    2026-11-15."""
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
        for name, price in (("Cleaning", "90.00"), ("Filling", "100.00")):
            _play(eng, owner, "add_item",
                  {"name": name, "price": price, "unit": "each", "kind": "service"},
                  monkeypatch, "2025-01-01")
        monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
        assert door.books_marked(eng) is True
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _rows(card):
    out = {}
    for row in card["rows"]:
        out.setdefault(row["label"], []).extend(row["amounts"])
    return out


def _lines(card):
    out = {}
    for row in card["rows"]:
        out.setdefault(row["label"], []).append(row["value"])
    return out


def _payment(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(t.payment).where(t.payment.c.number == number)).mappings().one())


def _refund(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(t.refund).where(t.refund.c.number == number)).mappings().one())


def _refund_allocations(eng, refund_id):
    with eng.connect() as conn:
        return [dict(r) for r in conn.execute(select(t.refund_allocation).where(
            t.refund_allocation.c.refund_id == refund_id)).mappings()]


def _posting_lines(eng, voucher_type, voucher_id):
    """(account number, side, amount, party name) of a posting, in line order."""
    le, p, a, party = m.ledger_entry, m.posting, m.account, m.party
    with eng.connect() as conn:
        rows = conn.execute(select(a.c.number, le.c.debit, le.c.credit, party.c.name)
                            .join(p, p.c.id == le.c.posting_id).join(a, a.c.id == le.c.account_id)
                            .outerjoin(party, party.c.id == le.c.party_id)
                            .where(p.c.voucher_type == voucher_type, p.c.voucher_id == voucher_id)
                            .order_by(le.c.line_no)).all()
    return [(r.number, "debit" if r.debit else "credit", r.debit or r.credit, r.name) for r in rows]


def _add_bank(eng, number, name, **kw):
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        parent = ledger.account_by_number(ctx, "1000")["id"]
        conn.execute(m.account.insert().values(id=f"acct-{number}", company_id=ctx.company_id, number=number,
                                               name=name, root_type="asset", account_type="bank",
                                               is_group=False, parent_id=parent, **kw))


def _invoice_180_paid_270(eng, owner, monkeypatch):
    """INV for 180.00 (2 x Cleaning) paid 270.00 by transfer; returns (invoice, payment numbers)."""
    _, invoice = _play(eng, owner, "create_invoice",
                       {"customer": "Bright Dental",
                        "items": [{"item": "Cleaning", "quantity": "2"}]},
                       monkeypatch)
    inv_number = invoice["data"]["number"]
    _, paid = _play(eng, owner, "record_payment",
                    {"customer": "Bright Dental", "amount": "270.00", "invoice": inv_number,
                     "method": "transfer"},
                    monkeypatch)
    return inv_number, paid["data"]["number"]


# --- 1. the worked example ---------------------------------------------------------------------------

def test_full_refund_consumes_the_credit_and_posts_dr_ar_cr_bank(books, monkeypatch):
    eng, owner = books
    _, pay_number = _invoice_180_paid_270(eng, owner, monkeypatch)
    assert _payment(eng, pay_number)["unallocated"] == Decimal("90.00")
    card, posted = _play(eng, owner, "refund_customer",
                         {"customer": "Bright Dental", "amount": "90.00"},
                         monkeypatch)
    assert card["title"] == "Refund a customer"
    values = _lines(card)
    assert values["Customer"] == ["Bright Dental"], values
    assert values["From account"] == ["1100 Bank"], values
    assert any(pay_number in v for v in values["Against"]), values["Against"]
    assert [b["text"] for b in card["books"]] == [
        "Accounts Receivable (Bright Dental) -90.00", "1100 Bank -90.00"]
    assert posted["data"]["amount"] == "90.00"
    assert posted["data"]["number"].startswith("REF-2026-")
    assert [(a["what"], a["value"]) for a in posted["amounts"]] == [("amount", "90.00")]
    assert posted["ledger"][0]["voucher_type"] == "sales_refund"
    assert [(ln["account"], ln["side"], ln["amount"], ln["party"]) for ln in posted["ledger"][0]["lines"]] == [
        ("1200", "debit", "90.00", "Bright Dental"), ("1100", "credit", "90.00", None)]
    assert _payment(eng, pay_number)["unallocated"] == Decimal("0.00")
    refund = _refund(eng, posted["data"]["number"])
    assert (refund["amount"], refund["currency"], refund["status"]) == (Decimal("90.00"), "USD", "submitted")
    allocs = _refund_allocations(eng, refund["id"])
    assert [(a["amount"], a["currency"]) for a in allocs] == [(Decimal("90.00"), "USD")]
    with eng.connect() as conn:
        pay_id = conn.execute(select(t.payment.c.id).where(t.payment.c.number == pay_number)).scalar_one()
    assert [a["payment_id"] for a in allocs] == [pay_id]
    assert _posting_lines(eng, "sales_refund", refund["id"]) == [
        ("1200", "debit", Decimal("90.00"), "Bright Dental"),
        ("1100", "credit", Decimal("90.00"), None)]


# --- 2. a part refund leaves credit on the same payment ----------------------------------------------

def test_part_refund_leaves_credit_on_the_same_payment(books, monkeypatch):
    eng, owner = books
    _, pay_number = _invoice_180_paid_270(eng, owner, monkeypatch)
    card, posted = _play(eng, owner, "refund_customer",
                         {"customer": "Bright Dental", "amount": "60.00", "method": "transfer",
                          "reference": "RET-1"},
                         monkeypatch)
    values = _lines(card)
    assert any(pay_number in v for v in values["Against"]), values["Against"]
    assert values["Method"] == ["transfer"], values
    assert values["Reference"] == ["RET-1"], values
    assert _payment(eng, pay_number)["unallocated"] == Decimal("30.00")
    refund = _refund(eng, posted["data"]["number"])
    assert (refund["method"], refund["reference"]) == ("transfer", "RET-1")
    allocs = _refund_allocations(eng, refund["id"])
    assert [a["amount"] for a in allocs] == [Decimal("60.00")]
    # the rest refunds too, leaving nothing
    _play(eng, owner, "refund_customer",
          {"customer": "Bright Dental", "amount": "30.00"},
          monkeypatch)
    assert _payment(eng, pay_number)["unallocated"] == Decimal("0.00")


# --- 3. oldest first across two payments --------------------------------------------------------------

def test_two_payments_refund_oldest_first(books, monkeypatch):
    eng, owner = books
    _, first = _play(eng, owner, "record_payment",
                     {"customer": "Bright Dental", "amount": "40.00", "date": "2026-11-14"},
                     monkeypatch)
    _, second = _play(eng, owner, "record_payment",
                      {"customer": "Bright Dental", "amount": "90.00"},
                      monkeypatch)
    first_number, second_number = first["data"]["number"], second["data"]["number"]
    assert _payment(eng, first_number)["unallocated"] == Decimal("40.00")
    assert _payment(eng, second_number)["unallocated"] == Decimal("90.00")
    card, posted = _play(eng, owner, "refund_customer",
                         {"customer": "Bright Dental", "amount": "100.00"},
                         monkeypatch)
    against = _lines(card)["Against"]
    assert len(against) == 2, against
    assert first_number in against[0] and second_number in against[1], against
    assert _payment(eng, first_number)["unallocated"] == Decimal("0.00")
    assert _payment(eng, second_number)["unallocated"] == Decimal("30.00")
    refund = _refund(eng, posted["data"]["number"])
    allocs = _refund_allocations(eng, refund["id"])
    with eng.connect() as conn:
        numbers = {r.id: r.number for r in conn.execute(select(t.payment.c.id, t.payment.c.number)).all()}
    by_number = sorted((numbers[a["payment_id"]], a["amount"]) for a in allocs)
    assert by_number == [(first_number, Decimal("40.00")), (second_number, Decimal("60.00"))]
    assert sum((a["amount"] for a in allocs), Decimal("0")) == Decimal("100.00")


# --- 4. more than the credit is refused ----------------------------------------------------------------

def test_refund_above_the_credit_is_refused_naming_the_refundable(books, monkeypatch):
    eng, owner = books
    _invoice_180_paid_270(eng, owner, monkeypatch)
    refused = _refuse(eng, owner, "refund_customer",
                      {"customer": "Bright Dental", "amount": "100.00"})
    assert refused["code"] == "refund_exceeds_credit"
    assert "90.00" in refused["text"], refused["text"]


def test_refund_with_no_credit_names_zero(books, monkeypatch):
    eng, owner = books
    _play(eng, owner, "create_invoice",
          {"customer": "Bright Dental",
           "items": [{"item": "Filling", "quantity": "3"}]},
          monkeypatch)
    refused = _refuse(eng, owner, "refund_customer",
                      {"customer": "Bright Dental", "amount": "10.00"})
    assert refused["code"] == "refund_exceeds_credit"
    assert "0.00" in refused["text"], refused["text"]


# --- 5. the bank resolves exactly as a payment --------------------------------------------------------

def test_unknown_bank_account_matches_the_payment_text(books, monkeypatch):
    eng, owner = books
    _invoice_180_paid_270(eng, owner, monkeypatch)
    refused = _refuse(eng, owner, "refund_customer",
                      {"customer": "Bright Dental", "amount": "10.00", "account": "Petty Box"})
    assert refused["code"] == "account_unknown"
    payment = _refuse(eng, owner, "record_payment",
                      {"customer": "Bright Dental", "amount": "10.00", "account": "Petty Box"})
    assert payment["code"] == "account_unknown"
    assert refused["text"] == payment["text"]


def test_several_unnamed_bank_accounts_ask_where_the_refund_came_from(books, monkeypatch):
    eng, owner = books
    _invoice_180_paid_270(eng, owner, monkeypatch)
    _add_bank(eng, "1110", "Savings")
    refused = _refuse(eng, owner, "refund_customer",
                      {"customer": "Bright Dental", "amount": "10.00"})
    assert refused["code"] == "account_ambiguous"
    assert [c["label"] for c in refused["choices"]] == ["1100 Bank", "1110 Savings"]
    payment = _refuse(eng, owner, "record_payment",
                      {"customer": "Bright Dental", "amount": "10.00"})
    assert payment["code"] == "account_ambiguous"
    assert refused["text"] == "Which account did the money come from: 1100 Bank, 1110 Savings?"
    assert payment["text"] == "Which account did the money go into: 1100 Bank, 1110 Savings?"
    assert refused["choices"] == payment["choices"]
    # a named bank account is used
    card, posted = _play(eng, owner, "refund_customer",
                         {"customer": "Bright Dental", "amount": "10.00", "account": "Savings"},
                         monkeypatch)
    assert _lines(card)["From account"] == ["1110 Savings"]
    assert [(ln["account"], ln["side"], ln["amount"]) for ln in posted["ledger"][0]["lines"]] == [
        ("1200", "debit", "10.00"), ("1110", "credit", "10.00")]


def test_bank_refusals_match_the_payment_rule(books, monkeypatch):
    eng, owner = books
    _invoice_180_paid_270(eng, owner, monkeypatch)
    assert _refuse(eng, owner, "refund_customer",
                   {"customer": "Bright Dental", "amount": "10.00", "account": "1200"})["code"] == "account_not_bank"
    _add_bank(eng, "1110", "Old Bank", frozen=True)
    assert _refuse(eng, owner, "refund_customer",
                   {"customer": "Bright Dental", "amount": "10.00", "account": "Old Bank"})["code"] == "account_frozen"


# --- the other refusals --------------------------------------------------------------------------------

def test_bad_amounts_are_refused(books, monkeypatch):
    eng, owner = books
    _invoice_180_paid_270(eng, owner, monkeypatch)
    for amount in ("0", "-5.00", "10.001"):
        refused = _refuse(eng, owner, "refund_customer",
                          {"customer": "Bright Dental", "amount": amount})
        assert refused["code"] == "bad_amount", amount


def test_unknown_customer_and_future_date_are_refused(books, monkeypatch):
    eng, owner = books
    _invoice_180_paid_270(eng, owner, monkeypatch)
    assert _refuse(eng, owner, "refund_customer",
                   {"customer": "Nobody", "amount": "10.00"})["code"] == "customer_unknown"
    with eng.connect() as conn:
        today = company_ctx(conn).today
    refused = _refuse(eng, owner, "refund_customer",
                      {"customer": "Bright Dental", "amount": "10.00",
                       "date": str(today + timedelta(days=1))})
    assert refused["code"] == "future_date"


def test_a_credit_note_is_not_refundable_credit(books, monkeypatch):
    eng, owner = books
    _, invoice = _play(eng, owner, "create_invoice",
                       {"customer": "Bright Dental",
                        "items": [{"item": "Filling", "quantity": "3"}]},
                       monkeypatch)
    _play(eng, owner, "create_credit_note",
          {"invoice": invoice["data"]["number"], "everything": True},
          monkeypatch)
    refused = _refuse(eng, owner, "refund_customer",
                      {"customer": "Bright Dental", "amount": "10.00"})
    assert refused["code"] == "refund_exceeds_credit"
    assert "0.00" in refused["text"], refused["text"]


def test_refund_numbers_run_REF_by_fiscal_year(books, monkeypatch):
    eng, owner = books
    _, pay = _play(eng, owner, "record_payment",
                   {"customer": "Bright Dental", "amount": "200.00"},
                   monkeypatch)
    assert pay["data"]["number"].startswith("PAY-2026-")
    _, first = _play(eng, owner, "refund_customer",
                     {"customer": "Bright Dental", "amount": "50.00"},
                     monkeypatch)
    _, second = _play(eng, owner, "refund_customer",
                      {"customer": "Bright Dental", "amount": "50.00"},
                      monkeypatch)
    assert first["data"]["number"] == "REF-2026-00001"
    assert second["data"]["number"] == "REF-2026-00002"
    assert first["data"]["number"][:8] == date(2026, 11, 15).strftime("REF-%Y-")[:8]
