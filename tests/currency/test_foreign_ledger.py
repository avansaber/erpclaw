"""Post ledger lines in a second currency: each line carries its transaction amount, the rate and its books amount."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx, new_id
from erpclaw_core.masters import create_party
from conftest import file_books

from erpclaw_core.setup import create_company

D = date(2026, 10, 1)
RATE = Decimal("1.085")
DUSTY_RATE = Decimal("3.33333333")


@pytest.fixture
def company(engine):
    """A fresh made-up company in USD with one customer."""
    engine = file_books(engine)
    name = "Foreign Ledger Co"
    create_company(engine, name)
    with engine.begin() as conn:
        create_party(company_ctx(conn, company_name=name), "customer", "Berlin Dental",
                     "billing@berlin-dental.example", "Berlin")
    return name


def acc(ctx, number):
    return ledger.account_by_number(ctx, number)["id"]


def customer(ctx):
    return ctx.conn.execute(select(m.party.c.id).where(m.party.c.company_id == ctx.company_id,
                                                       m.party.c.kind == "customer")).scalars().first()


def entries(conn, posting_id):
    return conn.execute(select(m.ledger_entry).where(m.ledger_entry.c.posting_id == posting_id)
                        .order_by(m.ledger_entry.c.line_no)).mappings().all()


def example_one(ctx):
    """800.00 EUR at 1.085 both sides: 868.00 and 868.00, no remainder."""
    return ledger.post(ctx, D, "sales_invoice", new_id(), [
        ledger.Line(acc(ctx, "1200"), debit=Decimal("800.00"), party_id=customer(ctx),
                    currency="EUR", rate=RATE),
        ledger.Line(acc(ctx, "4100"), credit=Decimal("800.00"), currency="EUR", rate=RATE)])


def test_example_one_posts_with_converted_books_amounts(engine, company):
    with engine.begin() as conn:
        ctx = company_ctx(conn, company_name=company)
        rows = entries(conn, example_one(ctx).posting_id)
        assert [(e["currency"], e["rate"], e["debit"], e["credit"], e["functional_currency"],
                 e["functional_debit"], e["functional_credit"], e["kind"]) for e in rows] == [
            ("EUR", RATE, Decimal("800.00"), Decimal("0.00"), "USD",
             Decimal("868.00"), Decimal("0.00"), "measured"),
            ("EUR", RATE, Decimal("0.00"), Decimal("800.00"), "USD",
             Decimal("0.00"), Decimal("868.00"), "measured")]


def test_example_two_needs_its_own_exchange_line(engine, company):
    with engine.begin() as conn:
        ctx = company_ctx(conn, company_name=company)
        a1200, a4100 = acc(ctx, "1200"), acc(ctx, "4100")
        cust = customer(ctx)
        bare = [ledger.Line(a1200, debit=Decimal("100.00"), party_id=cust, currency="EUR", rate=DUSTY_RATE),
                ledger.Line(a4100, credit=Decimal("50.00"), currency="EUR", rate=DUSTY_RATE),
                ledger.Line(a4100, credit=Decimal("50.00"), currency="EUR", rate=DUSTY_RATE)]
        with pytest.raises(Refusal) as caught:
            ledger.post(ctx, D, "sales_invoice", new_id(), bare)
        assert caught.value.code == "unbalanced"
    with engine.begin() as conn:
        ctx = company_ctx(conn, company_name=company)
        a1200, a4100, a6810 = acc(ctx, "1200"), acc(ctx, "4100"), acc(ctx, "6810")
        cust = customer(ctx)
        r = ledger.post(ctx, D, "sales_invoice", new_id(), [
            ledger.Line(a1200, debit=Decimal("100.00"), party_id=cust, currency="EUR", rate=DUSTY_RATE),
            ledger.Line(a4100, credit=Decimal("50.00"), currency="EUR", rate=DUSTY_RATE),
            ledger.Line(a4100, credit=Decimal("50.00"), currency="EUR", rate=DUSTY_RATE),
            ledger.Line(a6810, debit=Decimal("0.01"))])
        rows = entries(conn, r.posting_id)
        assert [(e["functional_debit"], e["functional_credit"]) for e in rows] == [
            (Decimal("333.33"), Decimal("0.00")), (Decimal("0.00"), Decimal("166.67")),
            (Decimal("0.00"), Decimal("166.67")), (Decimal("0.01"), Decimal("0.00"))]
        assert (rows[3]["currency"], rows[3]["rate"], rows[3]["kind"]) == ("USD", Decimal("1"), "measured")


@pytest.mark.parametrize("rate", [Decimal("0"), Decimal("0.00"), Decimal("1.000000001"), Decimal("-1.5")])
def test_a_foreign_line_needs_a_positive_rate_of_at_most_8_decimals(engine, company, rate):
    with engine.begin() as conn:
        ctx = company_ctx(conn, company_name=company)
        cust = customer(ctx)
        with pytest.raises(Refusal) as caught:
            ledger.post(ctx, D, "sales_invoice", new_id(), [
                ledger.Line(acc(ctx, "1200"), debit=Decimal("800.00"), party_id=cust,
                            currency="EUR", rate=rate),
                ledger.Line(acc(ctx, "4100"), credit=Decimal("800.00"), currency="EUR", rate=rate)])
        assert (caught.value.code, caught.value.message) == (
            "bad_rate", "A rate is positive with at most 8 decimals.")


def test_a_stated_books_amount_must_match_the_rate(engine, company):
    with engine.begin() as conn:
        ctx = company_ctx(conn, company_name=company)
        cust = customer(ctx)
        with pytest.raises(Refusal) as caught:
            ledger.post(ctx, D, "sales_invoice", new_id(), [
                ledger.Line(acc(ctx, "1200"), debit=Decimal("800.00"), party_id=cust,
                            currency="EUR", rate=RATE, functional_debit=Decimal("867.00")),
                ledger.Line(acc(ctx, "4100"), credit=Decimal("800.00"), currency="EUR", rate=RATE)])
        assert (caught.value.code, caught.value.message) == (
            "bad_functional", "The books amount does not match the rate.")


def test_books_and_transaction_sides_always_agree_in_sign(engine, company):
    with engine.begin() as conn:
        ctx = company_ctx(conn, company_name=company)
        cust = customer(ctx)
        with pytest.raises(Refusal) as caught:
            ledger.post(ctx, D, "sales_invoice", new_id(), [
                ledger.Line(acc(ctx, "1200"), debit=Decimal("800.00"), party_id=cust, currency="EUR",
                            rate=RATE, functional_credit=Decimal("868.00")),
                ledger.Line(acc(ctx, "4100"), credit=Decimal("800.00"), currency="EUR", rate=RATE)])
        assert caught.value.code == "bad_functional"


@pytest.mark.parametrize("stated", [True, False])
def test_dust_that_converts_to_zero_is_refused(engine, company, stated):
    """0.01 EUR at 0.00000001 converts to 0.00 USD: the books side would vanish, so the line is refused."""
    with engine.begin() as conn:
        ctx = company_ctx(conn, company_name=company)
        cust = customer(ctx)
        extra = {"functional_debit": Decimal("0.00")} if stated else {}
        with pytest.raises(Refusal) as caught:
            ledger.post(ctx, D, "sales_invoice", new_id(), [
                ledger.Line(acc(ctx, "1200"), debit=Decimal("0.01"), party_id=cust,
                            currency="EUR", rate=Decimal("0.00000001"), **extra),
                ledger.Line(acc(ctx, "4100"), credit=Decimal("0.01"), currency="EUR",
                            rate=Decimal("0.00000001"))])
        assert caught.value.code == "bad_functional"


def test_a_home_posting_behaves_exactly_as_today(engine, company):
    with engine.begin() as conn:
        ctx = company_ctx(conn, company_name=company)
        r = ledger.post(ctx, D, "journal", new_id(), [
            ledger.Line(acc(ctx, "1100"), debit=Decimal("12.34")),
            ledger.Line(acc(ctx, "4100"), credit=Decimal("12.34"))])
        rows = entries(conn, r.posting_id)
        assert [(e["currency"], e["rate"], e["functional_debit"], e["functional_credit"], e["kind"])
                for e in rows] == [("USD", Decimal("1"), Decimal("12.34"), Decimal("0.00"), "measured"),
                                   ("USD", Decimal("1"), Decimal("0.00"), Decimal("12.34"), "measured")]
        stated = ledger.post(ctx, D, "journal", new_id(), [
            ledger.Line(acc(ctx, "1100"), debit=Decimal("5.00"), currency="USD", rate=Decimal("1"),
                        functional_debit=Decimal("5.00"), functional_credit=Decimal("0.00")),
            ledger.Line(acc(ctx, "4100"), credit=Decimal("5.00"), currency="USD", rate=Decimal("1"),
                        functional_debit=Decimal("0.00"), functional_credit=Decimal("5.00"))])
        assert [(e["currency"], e["rate"]) for e in entries(conn, stated.posting_id)] == \
            [("USD", Decimal("1")), ("USD", Decimal("1"))]


def test_reverse_mirrors_a_foreign_posting(engine, company):
    with engine.begin() as conn:
        ctx = company_ctx(conn, company_name=company)
        r = example_one(ctx)
        rev = ledger.reverse(ctx, r.posting_id, date(2026, 10, 2))
        first, mirror = entries(conn, r.posting_id), entries(conn, rev.posting_id)
        assert len(first) == len(mirror) == 2
        for o, v in zip(first, mirror, strict=True):
            assert (v["account_id"], v["party_id"], v["currency"], v["rate"], v["kind"]) == \
                (o["account_id"], o["party_id"], o["currency"], o["rate"], o["kind"])
            assert (v["debit"], v["credit"], v["functional_debit"], v["functional_credit"]) == \
                (o["credit"], o["debit"], o["functional_credit"], o["functional_debit"])


def test_balance_and_trial_difference_read_books_amounts(engine, company):
    with engine.begin() as conn:
        ctx = company_ctx(conn, company_name=company)
        example_one(ctx)
        assert ledger.balance(ctx, acc(ctx, "1200"), date(2026, 10, 26)) == Decimal("868.00")
        assert ledger.trial_balance_difference(ctx) == 0


def test_the_chain_verifies_over_foreign_postings(engine, company):
    with engine.begin() as conn:
        ctx = company_ctx(conn, company_name=company)
        example_one(ctx)
        a1200, a4100, a6810 = acc(ctx, "1200"), acc(ctx, "4100"), acc(ctx, "6810")
        cust = customer(ctx)
        ledger.post(ctx, D, "sales_invoice", new_id(), [
            ledger.Line(a1200, debit=Decimal("100.00"), party_id=cust, currency="EUR", rate=DUSTY_RATE),
            ledger.Line(a4100, credit=Decimal("50.00"), currency="EUR", rate=DUSTY_RATE),
            ledger.Line(a4100, credit=Decimal("50.00"), currency="EUR", rate=DUSTY_RATE),
            ledger.Line(a6810, debit=Decimal("0.01"))])
        assert ledger.verify_chain(conn, ctx.company_id) is None


def test_a_foreign_line_refuses_the_rounding_service(engine, company):
    with engine.begin() as conn:
        ctx = company_ctx(conn, company_name=company)
        cust = customer(ctx)
        with pytest.raises(Refusal) as caught:
            ledger.balance_with_rounding(ctx, [
                ledger.Line(acc(ctx, "1200"), debit=Decimal("100.00"), party_id=cust,
                            currency="EUR", rate=DUSTY_RATE),
                ledger.Line(acc(ctx, "4100"), credit=Decimal("100.00"), currency="EUR", rate=DUSTY_RATE)])
        assert (caught.value.code, caught.value.message) == (
            "foreign_rounding", "A foreign posting balances with its own exchange line.")
