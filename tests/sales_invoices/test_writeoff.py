"""Write off an invoice nobody will pay, through the door on fresh made-up books.

The sale stands; an expense recognizes the loss. Full or part write-off posts
Dr 6830 Bad Debt Expense against Cr 1200. A fully written-off invoice gets
status `written_off`: it cannot be paid or cancelled, and its payment history
stays.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import administration as admin
from erpclaw_core import db, door, principals as pr, setup
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_sales import tables as t

from conftest import IS_SQLITE_RUN, drop_everything, empty_books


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


def _invoice(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(t.invoice).where(t.invoice.c.number == number)).mappings().one())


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


def _writeoffs(eng, inv_id):
    with eng.connect() as conn:
        return [dict(r) for r in conn.execute(select(t.writeoff).where(
            t.writeoff.c.invoice_id == inv_id)).mappings()]


def _make_300(eng, owner, monkeypatch):
    """A submitted 300.00 invoice for Bright Dental: 3 x Filling at 100.00."""
    _, invoice = _play(eng, owner, "create_invoice",
                       {"customer": "Bright Dental",
                        "items": [{"item": "Filling", "quantity": "3"}]},
                       monkeypatch)
    return invoice["data"]["number"]


# --- 1. the worked example in full ---------------------------------------------------------------

def test_full_writeoff_posts_expense_and_marks_written_off(books, monkeypatch):
    eng, owner = books
    number = _make_300(eng, owner, monkeypatch)
    card, posted = _play(eng, owner, "write_off_invoice", {"invoice": number}, monkeypatch)
    assert card["title"] == "Write off a bad debt"
    figures = _rows(card)
    assert figures["Outstanding"] == ["300.00"], figures
    assert figures["Write-off"] == ["300.00"], figures
    assert figures["Left"] == ["0.00"], figures
    assert [b["text"] for b in card["books"]] == [
        "Bad Debt Expense +300.00", "Accounts Receivable (Bright Dental) -300.00"]
    assert posted["data"] == {"number": number, "written_off": "300.00", "outstanding": "0.00"}
    assert [(a["what"], a["value"]) for a in posted["amounts"]] == [
        ("amount", "300.00"), ("outstanding", "0.00")]
    assert posted["ledger"][0]["voucher_type"] == "sales_write_off"
    assert [(ln["account"], ln["side"], ln["amount"], ln["party"]) for ln in posted["ledger"][0]["lines"]] == [
        ("6830", "debit", "300.00", None), ("1200", "credit", "300.00", "Bright Dental")]
    inv = _invoice(eng, number)
    assert (inv["outstanding"], inv["status"]) == (Decimal("0.00"), "written_off")
    rows = _writeoffs(eng, inv["id"])
    assert [(r["amount"], r["account"], r["currency"]) for r in rows] == [
        (Decimal("300.00"), "6830", "USD")]
    assert _posting_lines(eng, "sales_write_off", rows[0]["id"]) == [
        ("6830", "debit", Decimal("300.00"), None),
        ("1200", "credit", Decimal("300.00"), "Bright Dental")]


# --- 2. a part write-off keeps the invoice open ---------------------------------------------------

def test_part_writeoff_leaves_partly_paid(books, monkeypatch):
    eng, owner = books
    number = _make_300(eng, owner, monkeypatch)
    card, posted = _play(eng, owner, "write_off_invoice",
                         {"invoice": number, "amount": "50.00", "reason": "Goodwill"},
                         monkeypatch)
    figures = _rows(card)
    assert figures["Outstanding"] == ["300.00"], figures
    assert figures["Write-off"] == ["50.00"], figures
    assert figures["Left"] == ["250.00"], figures
    assert posted["data"] == {"number": number, "written_off": "50.00", "outstanding": "250.00"}
    inv = _invoice(eng, number)
    assert (inv["outstanding"], inv["status"]) == (Decimal("250.00"), "partly_paid")
    rows = _writeoffs(eng, inv["id"])
    assert [(r["amount"], r["reason"]) for r in rows] == [(Decimal("50.00"), "Goodwill")]
    assert _posting_lines(eng, "sales_write_off", rows[0]["id"]) == [
        ("6830", "debit", Decimal("50.00"), None),
        ("1200", "credit", Decimal("50.00"), "Bright Dental")]


def test_payment_after_a_part_writeoff_pays_in_full(books, monkeypatch):
    eng, owner = books
    number = _make_300(eng, owner, monkeypatch)
    _play(eng, owner, "write_off_invoice", {"invoice": number, "amount": "50.00"}, monkeypatch)
    _, paid = _play(eng, owner, "record_payment",
                    {"customer": "Bright Dental", "amount": "250.00", "invoice": number},
                    monkeypatch)
    assert number in paid["text"] and "250.00 USD" in paid["text"]
    inv = _invoice(eng, number)
    assert (inv["outstanding"], inv["status"]) == (Decimal("0.00"), "paid")


def test_full_writeoff_after_a_part_writeoff(books, monkeypatch):
    eng, owner = books
    number = _make_300(eng, owner, monkeypatch)
    _play(eng, owner, "write_off_invoice", {"invoice": number, "amount": "50.00"}, monkeypatch)
    _, posted = _play(eng, owner, "write_off_invoice", {"invoice": number}, monkeypatch)
    assert posted["data"] == {"number": number, "written_off": "250.00", "outstanding": "0.00"}
    inv = _invoice(eng, number)
    assert (inv["outstanding"], inv["status"]) == (Decimal("0.00"), "written_off")
    rows = _writeoffs(eng, inv["id"])
    assert sorted(r["amount"] for r in rows) == [Decimal("50.00"), Decimal("250.00")]


# --- 3. refusals ---------------------------------------------------------------------------------

def test_writeoff_above_the_outstanding_is_refused(books, monkeypatch):
    eng, owner = books
    number = _make_300(eng, owner, monkeypatch)
    refused = _refuse(eng, owner, "write_off_invoice", {"invoice": number, "amount": "400.00"})
    assert refused["code"] == "writeoff_exceeds_outstanding"
    assert "300.00" in refused["text"], refused["text"]  # names the outstanding


def test_writeoff_on_a_paid_invoice_is_refused(books, monkeypatch):
    eng, owner = books
    number = _make_300(eng, owner, monkeypatch)
    _play(eng, owner, "record_payment",
          {"customer": "Bright Dental", "amount": "300.00", "invoice": number},
          monkeypatch)
    assert _invoice(eng, number)["status"] == "paid"
    refused = _refuse(eng, owner, "write_off_invoice", {"invoice": number, "amount": "10.00"})
    assert refused["code"] == "invoice_not_open"


def test_writeoff_on_an_unknown_invoice_is_refused(books):
    eng, owner = books
    refused = _refuse(eng, owner, "write_off_invoice", {"invoice": "INV-2026-99999", "amount": "10.00"})
    assert refused["code"] == "invoice_unknown"


def test_writeoff_in_the_future_is_refused(books, monkeypatch):
    eng, owner = books
    number = _make_300(eng, owner, monkeypatch)
    refused = _refuse(eng, owner, "write_off_invoice", {"invoice": number, "date": "2026-11-16"})
    assert refused["code"] == "future_date"


# --- 4. a written-off invoice is closed to cancel and payment -------------------------------------

def test_written_off_invoice_refuses_cancel_and_payment(books, monkeypatch):
    eng, owner = books
    number = _make_300(eng, owner, monkeypatch)
    _play(eng, owner, "write_off_invoice", {"invoice": number}, monkeypatch)
    assert _invoice(eng, number)["status"] == "written_off"
    refused = _refuse(eng, owner, "cancel_invoice", {"invoice": number})
    assert refused["code"] == "is_written_off"
    assert number in refused["text"] and "written off" in refused["text"]
    refused = _refuse(eng, owner, "record_payment",
                      {"customer": "Bright Dental", "amount": "10.00", "invoice": number})
    assert refused["code"] == "invoice_not_open"


def test_written_off_keeps_its_payment_history(books, monkeypatch):
    eng, owner = books
    number = _make_300(eng, owner, monkeypatch)
    _play(eng, owner, "record_payment",
          {"customer": "Bright Dental", "amount": "100.00", "invoice": number},
          monkeypatch)
    _play(eng, owner, "write_off_invoice", {"invoice": number}, monkeypatch)
    inv = _invoice(eng, number)
    assert (inv["outstanding"], inv["status"]) == (Decimal("0.00"), "written_off")
    with eng.connect() as conn:
        allocs = conn.execute(select(t.allocation).where(
            t.allocation.c.company_id == inv["company_id"],
            t.allocation.c.invoice_id == inv["id"])).mappings().all()
    assert [a["amount"] for a in allocs] == [Decimal("100.00")]


def test_written_off_lists_under_all_but_not_open(books, monkeypatch):
    eng, owner = books
    number = _make_300(eng, owner, monkeypatch)
    _play(eng, owner, "write_off_invoice", {"invoice": number}, monkeypatch)
    opened = door.act(eng, "list_invoices", {"status": "open"}, owner)
    assert opened["kind"] == "read", opened
    assert number not in opened["text"]
    everything = door.act(eng, "list_invoices", {"status": "all"}, owner)
    assert everything["kind"] == "read", everything
    assert number in everything["text"] and "written_off" in everything["text"]


# --- 5. approval needs the reverse right ----------------------------------------------------------

def test_writeoff_approval_without_reverse_is_refused(books, monkeypatch):
    eng, owner = books
    number = _make_300(eng, owner, monkeypatch)
    with eng.begin() as conn:
        cid = company_ctx(conn).company_id
        if IS_SQLITE_RUN:  # file books refuse a second person at creation; seed the row as setup
            from erpclaw_core.common import new_id, now

            conn.execute(m.principal.insert().values(
                id=new_id(), name="NoReverse", kind="person", disabled=False, grants_version=1,
                token_sha256=None, created_at=now()))
            for perm in ("view", "draft", "approve", "post"):
                conn.execute(m.principal_grant.insert().values(
                    principal_id=conn.execute(select(m.principal.c.id).where(
                        m.principal.c.name == "NoReverse")).scalar_one(),
                    company_id=cid, permission=perm))
            norev = None  # read back below, once the row is committed
        else:
            token = admin.add_principal(conn, "NoReverse", ["view", "draft", "approve", "post"], [cid])
            norev = pr.authenticate(conn, token)
    norev = door.person(eng, "NoReverse")
    assert pr.rights_to_approve("write_off_invoice") == ("approve", "post", "reverse")
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    card = door.act(eng, "write_off_invoice", {"invoice": number}, owner)
    assert card["kind"] == "card", card
    refused = door.approve(eng, card["card_id"], card["digest"], norev)
    assert refused["kind"] == "refusal", refused
    # File books: the door refuses a second person before the card's own guard.
    assert refused["code"] == ("single_person" if IS_SQLITE_RUN else "forbidden")
    assert _invoice(eng, number)["status"] == "submitted"
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert _invoice(eng, number)["status"] == "written_off"
