"""A payment against an invoice revalued as of 30 Nov 2026 (reversed 1 Dec) counts the rate move once.

The books of the revaluation run: Rhein Motoren GmbH owes 400.00 EUR of 10 Nov (432.00 in the books at 1.08); the
run as of 30 Nov raises it to 436.00 at 1.09 against the unrealised account, reverses that on 1 Dec, and locks the
books through 30 Nov. A payment after the run posts its realised gain once; one dated on or before the run's date
is refused, since the run locked those days."""
from __future__ import annotations

from decimal import Decimal

import pytest

from erpclaw_core import door

from revaluation_books import (CUSTOMER, SUPPLIER, account_balance, approve, build, close, count_postings,
                               posting_lines)


@pytest.fixture
def revalued(monkeypatch, tmp_path):
    eng, owner, invoice, _ = build(monkeypatch, tmp_path)
    try:
        approve(eng, owner, "revalue_open_balances", {"as_of": "2026-11-30"})
        yield eng, owner, invoice
    finally:
        close(eng)


def _pay(eng, owner, invoice, day):
    return door.act(eng, "record_payment", {
        "invoice": invoice, "amount": "400.00", "currency": "EUR", "rate": "1.09", "date": day}, owner)


def _receivables(eng, owner, day):
    out = door.act(eng, "get_metric", {"metric": "receivables", "customer": CUSTOMER, "period": {
        "kind": "from_to", "start": "2026-11-01", "end": day}}, owner)
    assert out["kind"] == "read", out
    return out["data"]["value"]


def _paid(eng, owner, invoice, day):
    card = _pay(eng, owner, invoice, day)
    assert card["kind"] == "card", card
    rows = {row["label"]: row["value"] for row in card["rows"]}
    assert rows["Amount received"] == "400.00 EUR = 436.00 USD", rows
    assert rows["Exchange gain"] == "4.00 USD", rows
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"]["exchange_gain"] == "4.00", posted
    assert [line[2:] for line in posting_lines(eng, "sales_payment")] == [
        ("1100", "debit 436.00", None), ("1200", "credit 436.00", CUSTOMER),
        ("1200", "debit 4.00", CUSTOMER), ("6810", "credit 4.00", None)]
    assert all(line[0] == day for line in posting_lines(eng, "sales_payment"))
    return posted


def test_a_payment_after_the_reversal_counts_the_gain_once(revalued):
    eng, owner, invoice = revalued
    _paid(eng, owner, invoice, "2026-12-05")
    assert account_balance(eng, "6810", "2026-12-05") == Decimal("-4.00")
    assert account_balance(eng, "1200", "2026-12-05", CUSTOMER) == Decimal("0.00")
    # the run, its reversal and the payment: the unrealised account nets to zero across the three postings
    assert account_balance(eng, "6820", "2026-11-30") == Decimal("4.00")  # Rhein's credit 4.00, Berlin's debit 8.00
    assert account_balance(eng, "6820", "2026-12-05") == Decimal("0.00")
    assert _receivables(eng, owner, "2026-12-05") == "0.00"


def test_a_payment_dated_on_or_before_the_run_is_refused(revalued):
    eng, owner, invoice = revalued
    before = count_postings(eng)
    for day in ("2026-11-30", "2026-11-29"):
        out = _pay(eng, owner, invoice, day)
        assert (out["kind"], out["code"]) == ("refusal", "period_closed"), (day, out)
    assert count_postings(eng) == before
    assert account_balance(eng, "1200", "2026-11-30", CUSTOMER) == Decimal("436.00")
    assert account_balance(eng, "1200", "2026-12-10", CUSTOMER) == Decimal("432.00")
    assert account_balance(eng, "6810", "2026-12-10") == Decimal("0.00")
    assert _receivables(eng, owner, "2026-11-30") == "436.00"
    assert _receivables(eng, owner, "2026-12-10") == "432.00"


def test_a_payment_the_next_day_counts_the_rate_move_once(revalued):
    eng, owner, invoice = revalued
    _paid(eng, owner, invoice, "2026-12-01")
    assert account_balance(eng, "1200", "2026-12-01", CUSTOMER) == Decimal("0.00")
    assert account_balance(eng, "6810", "2026-12-01") == Decimal("-4.00")
    assert account_balance(eng, "6820", "2026-12-01") == Decimal("0.00")
    # the rate move of 4.00 on Rhein's 400.00 EUR is held once: 4.00 realised, nothing unrealised
    assert account_balance(eng, "6810", "2026-12-01") + account_balance(eng, "6820", "2026-12-01") == Decimal("-4.00")
    assert _receivables(eng, owner, "2026-12-01") == "0.00"


def test_a_supplier_payment_after_the_run_counts_the_rate_move_once(revalued):
    """The same rule on the payable side: Berlin Parts' 800.00 EUR bill (864.00 at 1.08) was raised to 872.00."""
    eng, owner, _ = revalued
    before = count_postings(eng)
    for day in ("2026-11-30", "2026-11-29"):
        out = door.act(eng, "pay_supplier", {"supplier": SUPPLIER, "amount": "800.00", "currency": "EUR",
                                             "rate": "1.09", "date": day}, owner)
        assert (out["kind"], out["code"]) == ("refusal", "period_closed"), (day, out)
    assert count_postings(eng) == before
    card, _ = approve(eng, owner, "pay_supplier", {"supplier": SUPPLIER, "amount": "800.00", "currency": "EUR",
                                                    "rate": "1.09", "date": "2026-12-01"})
    assert {row["label"]: row["value"] for row in card["rows"]}["Exchange loss"] == "8.00 USD"
    assert sorted(line[2:] for line in posting_lines(eng, "supplier_payment")) == [
        ("1100", "credit 872.00", None), ("2100", "credit 8.00", SUPPLIER),
        ("2100", "debit 872.00", SUPPLIER), ("6810", "debit 8.00", None)]
    assert account_balance(eng, "2100", "2026-12-01", SUPPLIER) == Decimal("0.00")
    assert account_balance(eng, "6810", "2026-12-01") == Decimal("8.00")
    assert account_balance(eng, "6820", "2026-12-01") == Decimal("0.00")
