"""Stripe's minor units come from Stripe's own rules, not the books' places, both ways.

Through the door on the demo books. An invoice in TWD, ISK, UGX, MGA, JPY, KES or USD gets a Stripe pay link whose
price is in Stripe's minor units: 1200 TWD is 120000 (Stripe charges TWD in two decimals); ISK and UGX are written as
two-decimal values; MGA and JPY are zero-decimal, so 45,000 MGA is 45000 though the books keep MGA at two places; KES,
which Stripe's page does not name, and USD have the page's default of two decimals. Stripe's paid result in the same
units is staged at the books' amount and posted, and the invoice is paid in full. A currency the page gives no rule
for (KWD, which the books keep at three places) and an amount Stripe cannot carry (45,000.50 MGA) are refused at the
card with words, before anything is sent. A Stripe result in a currency the page gives no rule for, or an amount
Stripe or the books cannot carry, is held by the check with words, and nothing is staged.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import door
from erpclaw_payments import tables as t

from pay_links_support import links, made_answer, owner, play, rows, stripe, switch_on_payments  # noqa: F401

TODAY = "2026-11-15"
PAID_AT = int(datetime(2026, 11, 15, 12, 0, tzinfo=timezone.utc).timestamp())
RATE_DAY = "2025-01-01"


def _invoice(engine, currency: str, rate: str | None, price: str | None) -> str:
    """An invoice of the demo books for Hooli in the currency, one line at the price, or two at the list price of
    28.00 USD; its number."""
    if rate is not None:
        play(engine, "set_exchange_rate", {"currency": currency, "rate": rate, "date": RATE_DAY})
    line = {"item": "Copper Wire", "quantity": "1", "rate": price} if price is not None else {
        "item": "Copper Wire", "quantity": "2"}
    _, done = play(engine, "create_invoice", {"customer": "Hooli", "currency": currency, "items": [line]})
    return done["data"]["number"]


def _listed(items: list) -> tuple[int, dict]:
    return 200, {"object": "list", "data": items, "has_more": False}


def _session(number: str, currency: str, total: int, fee: int) -> dict:
    """Stripe's paid checkout session for the invoice, in Stripe's minor units, with its charge's fee."""
    return {
        "id": f"cs_{currency}", "object": "checkout.session", "amount_total": total, "created": PAID_AT,
        "currency": currency.lower(), "metadata": {"erpclaw_invoice": number}, "payment_status": "paid",
        "status": "complete",
        "payment_intent": {"id": f"pi_{currency}", "object": "payment_intent", "latest_charge": {
            "id": f"ch_{currency}", "object": "charge",
            "balance_transaction": {"id": f"txn_{currency}", "fee": fee, "net": total - fee}}},
    }


def _answer_the_check(stripe, session: dict, balance: tuple[int, str]) -> None:
    """Stripe's answers to one check, in its order: sessions, refunds, disputes, payouts, balance."""
    minor, code = balance
    stripe.answer(_listed([session]), _listed([]), _listed([]), _listed([]),
                  (200, {"object": "balance", "available": [{"amount": minor, "currency": code.lower()}],
                         "pending": []}))


def _findings(engine) -> list[dict]:
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(select(t.finding).order_by(t.finding.c.staged_at)).mappings()]


@pytest.fixture
def books(engine, stripe, monkeypatch):
    """The demo books on a fixed day, payments switched on and set up, and Stripe scripted at the transport."""
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    switch_on_payments(engine)
    play(engine, "set_up_payments", {})
    return engine


@pytest.mark.parametrize("currency, rate, price, shown, minor, fee, paid, fee_paid, net", [
    ("TWD", "0.031", "1200", "1,200", 120000, 4300, "1200", "43", "1157"),
    ("ISK", "0.0072", "1500", "1,500", 150000, 4500, "1500", "45", "1455"),
    ("UGX", "0.0003", "37000", "37,000", 3700000, 111000, "37000", "1110", "35890"),
    ("MGA", "0.00022", "45000", "45,000.00", 45000, 1350, "45000.00", "1350.00", "43650.00"),
    ("JPY", "0.0067", "5000", "5,000", 5000, 180, "5000", "180", "4820"),
    ("KES", "0.0077", "1200", "1,200.00", 120000, 3600, "1200.00", "36.00", "1164.00"),
    ("USD", None, None, "56.00", 5600, 192, "56.00", "1.92", "54.08"),
])
def test_a_pay_link_and_its_paid_result_use_stripes_minor_units(
        books, stripe, currency, rate, price, shown, minor, fee, paid, fee_paid, net):
    """The pay link asks Stripe for the invoice in Stripe's minor units; Stripe's paid result in the same units is
    staged and posted at the books' amount, which pays the invoice in full."""
    engine = books
    number = _invoice(engine, currency, rate, price)
    card = door.act(engine, "make_pay_link", {"invoice": number, "provider": "stripe"}, owner(engine))
    assert card["kind"] == "card", card
    assert rows(card)["Amount"] == f"{shown} {currency}"
    stripe.answer(made_answer())
    done = door.approve(engine, card["card_id"], card["digest"], owner(engine))
    assert done["kind"] == "posted", done
    form = dict(stripe.form(0))
    assert form["line_items[0][price_data][currency]"] == currency.lower()
    assert form["line_items[0][price_data][unit_amount]"] == str(minor)

    _answer_the_check(stripe, _session(number, currency, minor, fee), (minor - fee, currency))
    out = door.act(engine, "check_payments", {"provider": "stripe"}, owner(engine))
    assert out["kind"] == "read", out
    assert out["data"]["findings"] == [{"kind": "paid", "invoice": number, "amount": paid, "currency": currency}]
    assert out["data"]["balance"] == {currency: net}
    [staged] = _findings(engine)
    assert (staged["amount"], staged["fee"]) == (Decimal(paid), Decimal(fee_paid))

    play(engine, "post_provider_results", {})
    again = door.act(engine, "make_pay_link", {"invoice": number, "provider": "stripe"}, owner(engine))
    assert (again["kind"], again["code"]) == ("refusal", "invoice_not_open"), again  # paid in full


@pytest.mark.parametrize("currency, rate, price, words", [
    ("KWD", "3.25", "101.500", "Stripe's page of currencies gives no rule for KWD amounts (these books keep it to 3 "
                               "decimal places), so Stripe cannot be asked for an amount in KWD."),
    ("MGA", "0.00022", "45000.50", "Stripe takes MGA in whole units only, so it cannot take 45,000.50 MGA."),
])
def test_the_card_refuses_what_stripe_cannot_take_and_sends_nothing(books, stripe, currency, rate, price, words):
    engine = books
    number = _invoice(engine, currency, rate, price)
    card = door.act(engine, "make_pay_link", {"invoice": number, "provider": "stripe"}, owner(engine))
    assert (card["kind"], card["code"]) == ("refusal", "provider_cannot_take"), card
    assert card["text"].endswith(words), card["text"]
    assert stripe.requests == [] and links(engine) == []


@pytest.mark.parametrize("currency, total, fee, why", [
    ("KWD", 101500, 3045, "Stripe gave an amount in KWD, but Stripe's page of currencies gives no rule for KWD "
                          "amounts (these books keep it to 3 decimal places)"),
    ("ISK", 150050, 4500, "Stripe gave 1500.50 ISK, but Stripe carries ISK in whole units only"),
    ("TWD", 120000, 5080, "Stripe gave 50.80 TWD, but these books keep TWD in whole units"),
])
def test_the_check_holds_a_stripe_amount_it_cannot_carry_and_stages_nothing(books, stripe, currency, total, fee,
                                                                             why):
    """A Stripe result is never guessed and never rounded: the check holds it with words and stages nothing.

    This test pinned a refusal of the whole check. One object the books cannot take no longer stops the check:
    it is held with the same reason in the owner's words, the check reads the sessions again without it, and the
    rest of the check goes on."""
    engine = books
    number = _invoice(engine, "USD", None, None)
    stripe.answer(made_answer())
    play(engine, "make_pay_link", {"invoice": number, "provider": "stripe"})
    session = _session(number, currency, total, fee)
    stripe.answer(_listed([session]))  # the first read names the object it cannot take; the check holds it
    _answer_the_check(stripe, session, (0, "usd"))
    out = door.act(engine, "check_payments", {"provider": "stripe"}, owner(engine))
    assert out["kind"] == "read", out
    words = (f"Stripe payment cs_{currency} cannot be taken: {why}. Record the payment by hand, then close this row "
             f"with close_provider_result for cs_{currency}.")
    assert out["data"]["held"] == [{"id": f"cs_{currency}", "invoice": number, "words": words}], out["data"]
    assert f"{number}: {words}" in out["text"], out["text"]
    assert _findings(engine) == []
    assert [r["state"] for r in links(engine)] == ["made"]
