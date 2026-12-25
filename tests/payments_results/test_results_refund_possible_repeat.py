"""A refund that may repeat one already recorded shows a "possible repeat" line on its card.

Through the door on the demo books (USD), with Stripe's answers scripted at the transport. Hooli pays a 56.00
invoice twice, by check and by card: the card payment posts on account, as 56.00 of credit. A part refund of that
credit recorded by hand, and the provider's refund of the same payment and amount from the staged results, would
count the one refund two times. Each card names the other refund, its number and its date, on a "Possible repeat"
line. It is a warning, not a refusal: the person may still go on, and the refund then posts. A refund of the same
payment and another amount shows no such line.

The same line shows on the card that records a provider's refund of an invoice whose payment was recorded by hand.
"""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import select

from erpclaw_core import door
from erpclaw_payments import tables as t
from erpclaw_sales import tables as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "payments_links"))

from pay_links_support import made_answer, owner, play, stripe, switch_on_payments  # noqa: E402,F401

TODAY = "2026-11-20"
CLEARING, BANK, RECEIVABLE = "1195", "1100", "1200"
POST, REFUND, HAND_PAID_REFUND = "post_provider_results", "refund_customer", "record_hand_paid_refund"


def _at(day: int) -> int:
    return int(datetime(2026, 11, day, 9, 0, tzinfo=timezone.utc).timestamp())


@pytest.fixture
def books(engine, stripe, monkeypatch):
    """The demo books on a fixed day, payments switched on and set up, and Stripe scripted at the transport."""
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    switch_on_payments(engine)
    play(engine, "set_up_payments", {})
    return engine


def _listed(*items) -> tuple[int, dict]:
    return 200, {"object": "list", "data": list(items), "has_more": False}


def _balance(minor: int) -> tuple[int, dict]:
    return 200, {"object": "balance", "available": [{"amount": minor, "currency": "usd"}], "pending": []}


def _session(number: str) -> dict:
    """Stripe's paid checkout session of 56.00 USD for the invoice on 16 Nov, with a fee of 1.92 USD."""
    return {
        "id": "cs_twice", "object": "checkout.session", "amount_total": 5600, "created": _at(16),
        "currency": "usd", "metadata": {"erpclaw_invoice": number}, "payment_status": "paid", "status": "complete",
        "payment_intent": {"id": "pi_twice", "object": "payment_intent", "latest_charge": {
            "id": "ch_twice", "object": "charge",
            "balance_transaction": {"id": "txn_twice", "object": "balance_transaction", "fee": 192,
                                    "currency": "usd"}}},
    }


def _refund(rid: str, minor: int, day: int, charge: str = "ch_twice", invoice: str | None = None) -> dict:
    return {"id": rid, "object": "refund", "amount": minor, "charge": charge, "created": _at(day),
            "currency": "usd", "metadata": {"erpclaw_invoice": invoice} if invoice else {}, "status": "succeeded"}


def _check(engine) -> dict:
    """One check of Stripe; its answers are scripted before: sessions, refunds, disputes, payouts, the balance."""
    out = door.act(engine, "check_payments", {"provider": "stripe"}, owner(engine))
    assert out["kind"] == "read", out
    return out


def _card(engine, action: str, fields: dict) -> dict:
    card = door.act(engine, action, dict(fields), owner(engine))
    assert card["kind"] == "card", card
    return card


def _approve(engine, card: dict) -> dict:
    done = door.approve(engine, card["card_id"], card["digest"], owner(engine))
    assert done["kind"] == "posted", done
    return done


def _values(card: dict, label: str) -> list[str]:
    return [row["value"] for row in card["rows"] if row["label"] == label]


def _lines(done: dict) -> list[tuple[str, str, str, str | None]]:
    """Each new ledger line: account, side, books amount, party."""
    return [(line["account"], line["side"], line["amount"], line.get("party"))
            for posting in done["ledger"] for line in posting["lines"]]


def _findings(engine) -> dict[str, dict]:
    with engine.connect() as conn:
        return {r["object_id"]: dict(r) for r in conn.execute(select(t.finding)).mappings()}


def _refunds(engine) -> list[tuple[str, str, str, str | None]]:
    """Every refund of the books: number, date, amount, reference."""
    with engine.connect() as conn:
        return [(r.number, r.posting_date.isoformat(), str(r.amount), r.reference) for r in conn.execute(
            select(st.refund).order_by(st.refund.c.posting_date, st.refund.c.number))]


def _credit(engine, number: str) -> str:
    with engine.connect() as conn:
        return str(conn.execute(select(st.payment.c.unallocated).where(
            st.payment.c.number == number)).scalar_one())


def test_a_hand_refund_and_the_providers_refund_of_the_same_payment_and_amount_name_each_other(books, stripe):
    """Hooli's 56.00 card payment stays as credit. The owner records a part refund of 20.00 by hand on 17 Nov: its
    card shows no possible repeat. Stripe's refund of 20.00 of the same payment, made on 18 Nov, is staged; the
    results card names the hand refund, its number and its date, on a "Possible repeat" line, and still posts when
    approved. The other way round: Stripe's refund of 5.00 of the same payment posts first, with no such line, since
    no refund of 5.00 stands; the owner's hand refund of 5.00 then names it, and posts too. 6.00 of credit is left."""
    engine = books
    _, made = play(engine, "create_invoice", {"customer": "Hooli", "items": [{"item": "Copper Wire",
                                                                             "quantity": "2"}]})
    number = made["data"]["number"]
    stripe.answer(made_answer(f"plink_{number}", f"https://buy.stripe.com/{number}"))
    play(engine, "make_pay_link", {"invoice": number, "provider": "stripe"})
    stripe.answer(_listed(_session(number)), _listed(), _listed(), _listed(), _balance(5408))
    _check(engine)
    play(engine, "record_payment", {"invoice": number, "amount": "56.00", "method": "check", "account": BANK})
    paid = _card(engine, POST, {})
    assert _values(paid, "Payment on account"), paid["rows"]
    _approve(engine, paid)
    card_payment = _findings(engine)["cs_twice"]["posted_ref"]
    assert _credit(engine, card_payment) == "56.00"

    # A part refund by hand: nothing to repeat yet.
    hand = _card(engine, REFUND, {"customer": "Hooli", "amount": "20.00", "date": "2026-11-17", "account": BANK})
    assert _values(hand, "Against") == [f"{card_payment} (20.00 of 56.00 credit)"], hand["rows"]
    assert _values(hand, "Possible repeat") == [], hand["rows"]
    first = _approve(engine, hand)["data"]["number"]

    # The provider's refund of the same payment and amount: the staged row's card names the hand refund.
    stripe.answer(_listed(_session(number)), _listed(_refund("re_twice_a", 2000, 18)), _listed(), _listed(),
                  _balance(3408))
    _check(engine)
    staged = _card(engine, POST, {})
    assert _values(staged, "Refund") == [f"{number}: 20.00 USD"], staged["rows"]
    assert _values(staged, "Possible repeat") == [
        f"{number}: refund {first} of 17 Nov 2026 already refunds the same amount of {card_payment}. "
        f"Post this refund only if it is a second one."], staged["rows"]
    done = _approve(engine, staged)
    assert done["text"] == "Posted 1 provider result totalling 20.00 USD.", done["text"]
    assert sorted(_lines(done)) == [(CLEARING, "credit", "20.00", None), (RECEIVABLE, "debit", "20.00", "Hooli")]
    second = _findings(engine)["re_twice_a"]["posted_ref"]
    assert second.startswith("REF-") and second != first, (first, second)
    assert _credit(engine, card_payment) == "16.00"

    # The other way round: the provider's refund of 5.00 posts first, and the hand refund of 5.00 names it.
    stripe.answer(_listed(_session(number)), _listed(_refund("re_twice_a", 2000, 18), _refund("re_twice_b", 500, 19)),
                  _listed(), _listed(), _balance(2908))
    _check(engine)
    staged = _card(engine, POST, {})
    assert _values(staged, "Refund") == [f"{number}: 5.00 USD"], staged["rows"]
    assert _values(staged, "Possible repeat") == [], staged["rows"]
    _approve(engine, staged)
    third = _findings(engine)["re_twice_b"]["posted_ref"]
    hand = _card(engine, REFUND, {"customer": "Hooli", "amount": "5.00", "account": BANK})
    assert _values(hand, "Against") == [f"{card_payment} (5.00 of 11.00 credit)"], hand["rows"]
    assert _values(hand, "Possible repeat") == [
        f"Refund {third} of 19 Nov 2026 already refunds the same amount of {card_payment}. "
        f"Record this refund only if it is a second one."], hand["rows"]
    fourth = _approve(engine, hand)["data"]["number"]

    assert _refunds(engine) == [(first, "2026-11-17", "20.00", None), (second, "2026-11-18", "20.00", "re_twice_a"),
                                (third, "2026-11-19", "5.00", "re_twice_b"), (fourth, "2026-11-20", "5.00", None)]
    assert _credit(engine, card_payment) == "6.00"


def test_the_card_of_a_providers_refund_of_a_hand_paid_invoice_names_a_hand_refund_of_it(books, stripe):
    """Hooli's card payment of 80.00 on a 56.00 invoice is recorded by hand, 24.00 staying as credit, and the owner
    records a part refund of 10.00 of it by hand. Stripe's refund of 10.00 of that charge is staged with no paid
    result; the card that records it against the hand payment names the hand refund, and still posts."""
    engine = books
    _, made = play(engine, "create_invoice", {"customer": "Hooli", "items": [{"item": "Copper Wire",
                                                                             "quantity": "2"}]})
    number = made["data"]["number"]
    _, paid = play(engine, "record_payment", {"invoice": number, "amount": "80.00", "method": "card", "account": BANK})
    payment = paid["data"]["number"]
    # both refunds are dated on the day of the payment: a refund dated before its payment is refused
    hand = _card(engine, REFUND, {"customer": "Hooli", "amount": "10.00", "date": "2026-11-20", "account": BANK})
    assert _values(hand, "Against") == [f"{payment} (10.00 of 24.00 credit)"], hand["rows"]
    first = _approve(engine, hand)["data"]["number"]

    stripe.answer(_listed(), _listed(_refund("re_hand", 1000, 20, "ch_hand", number)), _listed(), _listed(),
                  _balance(0))
    _check(engine)
    card = _card(engine, HAND_PAID_REFUND, {"invoice": number})
    assert _values(card, "Possible repeat") == [
        f"Refund {first} of 20 Nov 2026 already refunds the same amount of {payment}. "
        f"Record this refund only if it is a second one."], card["rows"]
    done = _approve(engine, card)
    assert sorted(_lines(done)) == [(BANK, "credit", "10.00", None), (RECEIVABLE, "debit", "10.00", "Hooli")]
    assert _findings(engine)["re_hand"]["state"] == "posted"
    assert _credit(engine, payment) == "4.00"
