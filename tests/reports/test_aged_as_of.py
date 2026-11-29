"""Aged reports as of a date, and unallocated payment credit.

The open amount of each document is the amount as of the date, from what was posted on or before it: a payment,
a cancel or a reversal dated later does not count yet. A payment's unallocated credit is a row of its own, as
ERPNext's accounts receivable report shows it, so the total is what the receivable account holds on that date.
"""
from __future__ import annotations

from datetime import date

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, ledger, setup
from erpclaw_core.common import company_ctx

TODAY = "2026-04-20"
CUSTOMER = "Acme Corporation"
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


def _pay(eng, owner, amount, day, invoice=None):
    fields = {"customer": CUSTOMER, "amount": amount, "date": day}
    if invoice is not None:
        fields["invoice"] = invoice
    return _approve(eng, owner, "record_payment", fields)["data"]["number"]


def _aged(eng, owner, as_of=None):
    fields = {"report": "aged_receivables"}
    if as_of is not None:
        fields["as_of"] = as_of
    res = door.act(eng, "get_report", fields, owner)
    assert res["kind"] == "read", res
    return res


def _rows(res):
    return [(r["invoice"], r["outstanding"]) for r in res["data"]["rows"]]


def _receivable(eng, as_of: str):
    """The receivable account's books balance on the date: the figure the report must add up to."""
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        return format(ledger.balance(ctx, ledger.account_by_number(ctx, "1200")["id"], date.fromisoformat(as_of)),
                      "f")


def test_a_payment_after_the_date_does_not_count_yet(books, monkeypatch):
    eng, owner = books
    number = _invoice(eng, owner, monkeypatch, "2026-03-01")
    _pay(eng, owner, "100.00", "2026-04-15", invoice=number)
    then = _aged(eng, owner, "2026-03-31")
    assert _rows(then) == [(number, "100.00")]
    assert then["data"]["total"] == "100.00" == _receivable(eng, "2026-03-31")
    assert then["text"].startswith("100.00 owed at 31 Mar 2026: 100.00 current."), then["text"]
    now = _aged(eng, owner)
    assert (_rows(now), now["data"]["total"]) == ([], "0")


def test_a_cancel_and_a_reversal_after_the_date_do_not_count_yet(books, monkeypatch):
    eng, owner = books
    paid = _invoice(eng, owner, monkeypatch, "2026-03-01")
    cancelled = _invoice(eng, owner, monkeypatch, "2026-03-02")
    payment = _pay(eng, owner, "100.00", "2026-03-20", invoice=paid)
    _approve(eng, owner, "reverse_payment", {"payment": payment, "date": "2026-04-10"})
    _approve(eng, owner, "cancel_invoice", {"invoice": cancelled, "date": "2026-04-10"})

    before_payment = _aged(eng, owner, "2026-03-15")
    assert _rows(before_payment) == [(paid, "100.00"), (cancelled, "100.00")]
    assert before_payment["data"]["total"] == "200.00" == _receivable(eng, "2026-03-15")
    paid_then = _aged(eng, owner, "2026-03-31")
    assert _rows(paid_then) == [(cancelled, "100.00")]
    assert paid_then["data"]["total"] == "100.00" == _receivable(eng, "2026-03-31")
    now = _aged(eng, owner)
    assert _rows(now) == [(paid, "100.00")]
    assert now["data"]["total"] == "100.00" == _receivable(eng, TODAY)


def test_unallocated_credit_is_a_row_of_its_own(books, monkeypatch):
    """Acme pays 150.00 on an invoice of 100.00, then is invoiced 100.00 again: Acme owes 50.00."""
    eng, owner = books
    first = _invoice(eng, owner, monkeypatch, "2026-03-01")
    payment = _pay(eng, owner, "150.00", "2026-03-05", invoice=first)
    second = _invoice(eng, owner, monkeypatch, "2026-03-10")

    now = _aged(eng, owner)
    assert sorted(_rows(now)) == sorted([(second, "100.00"), (payment, "-50.00")])
    assert now["data"]["total"] == "50.00" == _receivable(eng, TODAY)
    credit = next(r for r in now["data"]["rows"] if r["invoice"] == payment)
    assert credit == {"customer": CUSTOMER, "invoice": payment, "posting_date": "2026-03-05",
                      "due_date": "2026-03-05", "age_days": 46, "outstanding": "-50.00", "bucket": "31_60",
                      "kind": "unallocated_credit"}
    assert now["data"]["subtotals"] == [{"customer": CUSTOMER, "total": "50.00", "buckets": {
        "current": "0", "1_30": "100.00", "31_60": "-50.00", "61_90": "0", "over_90": "0"}}]
    assert f"  {CUSTOMER}  {payment}  unallocated credit from 05 Mar 2026  -50.00  31-60 days" in now["text"]

    before_payment = _aged(eng, owner, "2026-03-04")
    assert _rows(before_payment) == [(first, "100.00")]


def test_a_refund_lowers_the_credit_from_its_date(books, monkeypatch):
    eng, owner = books
    first = _invoice(eng, owner, monkeypatch, "2026-03-01")
    payment = _pay(eng, owner, "150.00", "2026-03-05", invoice=first)
    _approve(eng, owner, "refund_customer", {"customer": CUSTOMER, "amount": "20.00", "date": "2026-04-01"})
    assert _rows(_aged(eng, owner, "2026-03-31")) == [(payment, "-50.00")]
    now = _aged(eng, owner)
    assert _rows(now) == [(payment, "-30.00")]
    assert now["data"]["total"] == "-30.00" == _receivable(eng, TODAY)


def test_an_opening_item_paid_after_the_date_is_still_owed_then(books):
    eng, owner = books
    _approve(eng, owner, "record_opening_position", {
        "customer_lines": [{"customer": CUSTOMER, "amount": "200.00", "old_reference": "OLD-1"}]})
    _pay(eng, owner, "200.00", "2026-04-15")
    then = _aged(eng, owner, "2026-03-31")
    assert _rows(then) == [("OLD-1", "200.00")]
    assert then["data"]["total"] == "200.00" == _receivable(eng, "2026-03-31")
    assert _rows(_aged(eng, owner)) == []


def test_payables_a_payment_after_the_date_does_not_count_yet(books):
    eng, owner = books
    _approve(eng, owner, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "Electricity", "amount": "100.00"}],
        "date": "2026-03-01", "due_date": "2026-03-31"})
    _approve(eng, owner, "pay_supplier", {"supplier": SUPPLIER, "amount": "100.00", "date": "2026-04-15"})
    res = door.act(eng, "get_report", {"report": "aged_payables", "as_of": "2026-03-31"}, owner)
    assert res["kind"] == "read", res
    assert res["data"]["total"] == "100.00"


def test_every_date_ties_to_the_receivable_account(books, monkeypatch, tmp_path):
    """Payments, a part credit, a discount, a write-off, a refund, a reversal, an opening item and a foreign
    invoice part paid at another rate: on each date the report adds up to the receivable account, and today each
    open amount is the one stored on its document."""
    from sqlalchemy import select

    from erpclaw_sales import tables as t

    replay = tmp_path / "replay_empty" / "api.frankfurter.dev"
    replay.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay_empty"))
    eng, owner = books
    _approve(eng, owner, "add_item", {"name": "Hour", "price": "10.00"})
    _approve(eng, owner, "set_exchange_rate", {"currency": "EUR", "rate": "1.085", "date": "2026-03-01"})
    _approve(eng, owner, "record_opening_position", {
        "customer_lines": [{"customer": CUSTOMER, "amount": "200.00", "old_reference": "OLD-1"}]})

    def invoice(day, items, currency=None):
        monkeypatch.setenv("ERPCLAW_TODAY", day)
        fields = {"customer": CUSTOMER, "items": items}
        if currency is not None:
            fields["currency"] = currency
        number = _approve(eng, owner, "create_invoice", fields)["data"]["number"]
        monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
        return number

    part_paid = invoice("2026-03-01", [{"item": "Service", "quantity": "1"}])
    _pay(eng, owner, "40.00", "2026-03-05", invoice=part_paid)
    credited = invoice("2026-03-02", [{"item": "Hour", "quantity": "10"}])
    _approve(eng, owner, "create_credit_note", {"invoice": credited, "items": [{"item": "Hour", "quantity": "2"}],
                                                "date": "2026-03-06"})
    discounted = invoice("2026-03-03", [{"item": "Service", "quantity": "1"}])
    _approve(eng, owner, "apply_invoice_discount", {"invoice": discounted, "amount": "10.00", "date": "2026-03-06"})
    written = invoice("2026-03-04", [{"item": "Service", "quantity": "1"}])
    _approve(eng, owner, "write_off_invoice", {"invoice": written, "amount": "30.00", "date": "2026-03-07"})
    overpaid = invoice("2026-03-05", [{"item": "Service", "quantity": "1"}])
    _pay(eng, owner, "150.00", "2026-03-08", invoice=overpaid)
    _approve(eng, owner, "refund_customer", {"customer": CUSTOMER, "amount": "20.00", "date": "2026-03-09"})
    bounced = invoice("2026-03-06", [{"item": "Service", "quantity": "1"}])
    payment = _pay(eng, owner, "100.00", "2026-03-09", invoice=bounced)
    _approve(eng, owner, "reverse_payment", {"payment": payment, "date": "2026-03-10"})
    foreign = invoice("2026-03-10", [{"item": "Service", "quantity": "1", "rate": "800.00"}], currency="EUR")
    _approve(eng, owner, "record_payment", {"customer": CUSTOMER, "amount": "300.00", "invoice": foreign,
                                            "currency": "EUR", "rate": "1.09", "date": "2026-03-12"})
    _approve(eng, owner, "record_payment", {"customer": CUSTOMER, "amount": "50.00", "oldest_first": True,
                                            "date": "2026-03-15"})

    for day in ("2026-03-01", "2026-03-05", "2026-03-06", "2026-03-08", "2026-03-09", "2026-03-10",
                "2026-03-12", "2026-03-15", "2026-03-31", TODAY):
        assert _aged(eng, owner, day)["data"]["total"] == _receivable(eng, day), day

    now = _aged(eng, owner)
    by = {r["invoice"]: r for r in now["data"]["rows"]}
    with eng.connect() as conn:
        for row in conn.execute(select(t.invoice).where(t.invoice.c.status != "draft")).mappings():
            if row["functional_outstanding"] == 0:
                assert row["number"] not in by
                continue
            listed = by[row["number"]]
            assert listed["outstanding"] == format(row["functional_outstanding"], "f"), row["number"]
            assert listed.get("transaction_outstanding", listed["outstanding"]) == format(row["outstanding"], "f")
        credit = {r["number"]: r for r in conn.execute(select(t.payment).where(
            t.payment.c.status == "submitted")).mappings() if r["unallocated"] != 0}
    assert {n: r["outstanding"] for n, r in by.items() if r.get("kind") == "unallocated_credit"} == {
        n: format(-r["unallocated"], "f") for n, r in credit.items()}
    assert by[foreign]["outstanding"] == "542.50" and by[foreign]["transaction_outstanding"] == "500.00"
    assert by["OLD-1"]["outstanding"] == "150.00"
