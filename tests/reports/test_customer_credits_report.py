"""Customer credits on a date: payments not yet used, per customer.

An overpayment and a payment with no invoice both leave credit. The credit
on a date counts what was posted on or before it, less refunds dated by
then. A payment reversed after a refund leaves a debt, not credit.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

import erpclaw_reports.builders.customer_credits as credits_builder
from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core.common import Refusal

TODAY = "2026-04-20"
CUSTOMER = "Acme Corporation"
OTHER = "Globex"
SUPPLIER = "City Power"


def _approve(eng, owner, action, fields):
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _approve(eng, owner, "set_up_company", {
            "name": "As Of Co", "currency": "USD", "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"})
        _approve(eng, owner, "add_customer", {"name": CUSTOMER})
        _approve(eng, owner, "add_customer", {"name": OTHER})
        _approve(eng, owner, "add_supplier", {"name": SUPPLIER})
        _approve(eng, owner, "add_item", {"name": "Service", "price": "100.00"})
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _invoice(eng, owner, monkeypatch, day):
    """Invoices post at today: the day is today while the card is made and approved."""
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    number = _approve(eng, owner, "create_invoice", {
        "customer": CUSTOMER, "items": [{"item": "Service", "quantity": "1"}]})["data"]["number"]
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    return number


def _pay(eng, owner, amount, day, invoice=None, customer=CUSTOMER):
    fields = {"customer": customer, "amount": amount, "date": day}
    if invoice is not None:
        fields["invoice"] = invoice
    return _approve(eng, owner, "record_payment", fields)["data"]["number"]


def _credits(eng, owner, **fields):
    res = door.act(eng, "get_report", {"report": "customer_credits", **fields}, owner)
    assert res["kind"] == "read", res
    return res


def _aged(eng, owner, as_of=None):
    fields = {"report": "aged_receivables"}
    if as_of is not None:
        fields["as_of"] = as_of
    res = door.act(eng, "get_report", fields, owner)
    assert res["kind"] == "read", res
    return res


def _rows(res):
    return [(r["customer"], r["payment"], r["posting_date"], r["credit"]) for r in res["data"]["rows"]]


def _two_credits(books, monkeypatch):
    eng, owner = books
    invoice = _invoice(eng, owner, monkeypatch, "2026-03-01")
    first = _pay(eng, owner, "150.00", "2026-03-05", invoice=invoice)
    second = _pay(eng, owner, "80.00", "2026-04-02", customer=OTHER)
    return first, second


def test_an_overpayment_and_a_payment_with_no_invoice_are_credits(books, monkeypatch):
    eng, owner = books
    first, second = _two_credits(books, monkeypatch)
    res = _credits(eng, owner)
    assert _rows(res) == [
        (CUSTOMER, first, "2026-03-05", "50.00"),
        (OTHER, second, "2026-04-02", "80.00"),
    ]
    assert res["data"]["subtotals"] == [
        {"customer": CUSTOMER, "total": "50.00"},
        {"customer": OTHER, "total": "80.00"},
    ]
    assert res["data"]["total"] == "130.00"
    assert res["data"]["report"] == "customer_credits"
    assert res["data"]["as_of"] == TODAY
    assert res["data"]["currency"] == "USD"
    assert res["data"]["customer"] is None
    assert res["text"].startswith(
        "130.00 of credit held for customers at 20 Apr 2026: 2 payments."), res["text"]
    assert f"  {CUSTOMER}  {first} from 05 Mar 2026  50.00" in res["text"]
    assert f"  {OTHER}  {second} from 02 Apr 2026  80.00" in res["text"]


def test_the_date_counts_and_a_refund_lowers_the_credit_from_its_date(books, monkeypatch):
    eng, owner = books
    first, second = _two_credits(books, monkeypatch)
    _approve(eng, owner, "refund_customer",
             {"customer": CUSTOMER, "amount": "20.00", "date": "2026-04-10"})

    march = _credits(eng, owner, as_of="2026-03-31")
    assert _rows(march) == [(CUSTOMER, first, "2026-03-05", "50.00")]
    assert march["data"]["total"] == "50.00"

    before_refund = _credits(eng, owner, as_of="2026-04-09")
    assert before_refund["data"]["total"] == "130.00"

    now = _credits(eng, owner)
    assert _rows(now) == [
        (CUSTOMER, first, "2026-03-05", "30.00"),
        (OTHER, second, "2026-04-02", "80.00"),
    ]
    assert now["data"]["total"] == "110.00"

    in_march = _credits(eng, owner, period={
        "kind": "from_to", "start": "2026-03-01", "end": "2026-03-31"})
    assert in_march["data"]["as_of"] == "2026-03-31"
    assert in_march["data"]["total"] == "50.00"


def test_a_later_date_and_a_period_ending_later_are_capped_with_their_notes(books, monkeypatch):
    eng, owner = books
    _two_credits(books, monkeypatch)

    later = _credits(eng, owner, as_of="2026-04-30")
    assert later["data"]["as_of"] == "2026-04-20"
    assert later["data"]["total"] == "130.00"
    assert " (today; you asked for 30 Apr 2026)" in later["text"]

    this_month = _credits(eng, owner, period={"kind": "this_month"})
    assert this_month["data"]["as_of"] == "2026-04-20"
    assert this_month["data"]["total"] == "130.00"
    assert " (today; the period ends 30 Apr 2026)" in this_month["text"]


def test_the_total_is_aged_receivables_credit_rows_and_the_refundable_credit(books, monkeypatch):
    from sqlalchemy import select

    from erpclaw_core import models as m
    from erpclaw_sales import tables as t

    eng, owner = books
    _two_credits(books, monkeypatch)
    _approve(eng, owner, "refund_customer",
             {"customer": CUSTOMER, "amount": "20.00", "date": "2026-04-10"})

    for day in ("2026-03-31", "2026-04-09", None):
        credits = _credits(eng, owner, **({"as_of": day} if day is not None else {}))
        aged_rows = [
            Decimal(r["outstanding"]) for r in _aged(eng, owner, day)["data"]["rows"]
            if r.get("kind") == "unallocated_credit" and Decimal(r["outstanding"]) < 0
        ]
        assert Decimal(credits["data"]["total"]) == -sum(aged_rows, Decimal("0")), day

    now = _credits(eng, owner)
    subtotal = next(s["total"] for s in now["data"]["subtotals"] if s["customer"] == CUSTOMER)
    assert subtotal == "30.00"
    with eng.connect() as conn:
        stored = conn.execute(
            select(t.payment.c.unallocated)
            .join(m.party, m.party.c.id == t.payment.c.customer_id)
            .where(m.party.c.name == CUSTOMER, t.payment.c.status == "submitted")
        ).scalars().all()
    assert Decimal(subtotal) == sum((Decimal(str(v)) for v in stored), Decimal("0"))


def test_a_payment_reversed_after_a_refund_is_not_a_credit(books, monkeypatch):
    eng, owner = books
    invoice = _invoice(eng, owner, monkeypatch, "2026-03-01")
    payment = _pay(eng, owner, "150.00", "2026-03-05", invoice=invoice)
    _approve(eng, owner, "refund_customer",
             {"customer": CUSTOMER, "amount": "20.00", "date": "2026-04-01"})
    _approve(eng, owner, "reverse_payment", {"payment": payment, "date": "2026-04-10"})

    before_reversal = _credits(eng, owner, as_of="2026-04-05")
    assert _rows(before_reversal) == [(CUSTOMER, payment, "2026-03-05", "30.00")]

    now = _credits(eng, owner)
    assert now["data"]["rows"] == []
    assert now["data"]["total"] == "0"
    assert now["text"] == "No customer holds credit at 20 Apr 2026."

    aged = _aged(eng, owner)
    by_invoice = {r["invoice"]: r["outstanding"] for r in aged["data"]["rows"]}
    assert by_invoice[invoice] == "100.00"
    assert by_invoice[payment] == "20.00"


def test_a_foreign_overpayment_shows_both_figures(books, monkeypatch, tmp_path):
    replay = tmp_path / "replay_empty" / "api.frankfurter.dev"
    replay.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay_empty"))
    eng, owner = books
    _approve(eng, owner, "set_exchange_rate",
             {"currency": "EUR", "rate": "1.085", "date": "2026-03-01"})

    monkeypatch.setenv("ERPCLAW_TODAY", "2026-03-10")
    invoice = _approve(eng, owner, "create_invoice", {
        "customer": CUSTOMER, "currency": "EUR",
        "items": [{"item": "Service", "quantity": "1", "rate": "100.00"}]})["data"]["number"]
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    payment = _approve(eng, owner, "record_payment", {
        "customer": CUSTOMER, "amount": "150.00", "invoice": invoice,
        "currency": "EUR", "rate": "1.09", "date": "2026-03-12"})["data"]["number"]

    res = _credits(eng, owner)
    assert res["data"]["rows"] == [{
        "customer": CUSTOMER, "payment": payment, "posting_date": "2026-03-12",
        "credit": "54.50", "transaction_currency": "EUR", "transaction_credit": "50.00",
    }]
    assert res["data"]["total"] == "54.50"
    assert res["data"]["subtotals"] == [{"customer": CUSTOMER, "total": "54.50"}]
    assert "54.50 (50.00 EUR)" in res["text"]


def test_one_customer_an_unknown_one_and_no_credit(books, monkeypatch):
    eng, owner = books

    empty = _credits(eng, owner)
    assert empty["data"]["rows"] == []
    assert empty["data"]["total"] == "0"
    assert empty["text"] == "No customer holds credit at 20 Apr 2026."

    unknown = door.act(eng, "get_report",
                       {"report": "customer_credits", "customer": "Nobody Xyz"}, owner)
    assert unknown["kind"] == "refusal"
    assert unknown["code"] == "customer_unknown"

    _first, second = _two_credits(books, monkeypatch)
    only = _credits(eng, owner, customer=OTHER)
    assert _rows(only) == [(OTHER, second, "2026-04-02", "80.00")]
    assert only["data"]["customer"] == OTHER
    assert only["data"]["total"] == "80.00"
    assert "for Globex" in only["text"]
    assert CUSTOMER not in only["text"]


def test_sales_switched_off_says_so(books, monkeypatch):
    eng, owner = books

    def refused(ctx, _caller, _service, _args):
        raise Refusal("The sales plugin is not enabled.", "plugin_not_enabled")

    monkeypatch.setattr(credits_builder, "call_service", refused)
    res = _credits(eng, owner)
    assert res["text"] == "Customer credits cannot be shown: the sales app is switched off."
    assert res["data"]["total"] is None
    assert res["data"]["rows"] == []
