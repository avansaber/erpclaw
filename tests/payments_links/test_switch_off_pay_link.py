"""Switching a pay link off from a card that changes its invoice: the card says so, the link goes off, and
Stripe's answer only decides whether the switch-off is confirmed; it never fails the card."""
from __future__ import annotations

import pytest

from erpclaw_core.common import Refusal, company_ctx, now
from erpclaw_core.plugins import call_service
from erpclaw_payments import link_off
from erpclaw_payments import tables as t

from pay_links_support import NO_ANSWER, invoice, links, made_answer, make, play, rows, stripe, switch_on_payments  # noqa: F401

LEAKY = "No such payment link: rk_live_words_of_the_provider"


def _made(engine, stripe):
    switch_on_payments(engine)
    number = invoice(engine)
    stripe.answer(made_answer())
    make(engine, number)
    return number


def _cancel(engine, number):
    card, done = play(engine, "cancel_invoice", {"invoice": number})
    return card, done


@pytest.mark.parametrize("answer, confirmed", [
    ((200, {"id": "plink_1", "active": False}), True),
    ((404, {"error": {"message": LEAKY}}), True),
    (NO_ANSWER, False),
    ((500, {"error": {"message": LEAKY}}), False),
    ((401, {"error": {"message": LEAKY}}), False),
    ((403, {"error": {"message": LEAKY}}), False),
    ((429, {"error": {"message": LEAKY}}), False),
])
def test_the_cancel_card_switches_a_made_link_off(engine, stripe, answer, confirmed):
    number = _made(engine, stripe)
    stripe.answer(answer)
    card, done = _cancel(engine, number)
    assert rows(card)["Pay link"] == f"The Stripe pay link of {number} is switched off by this card."
    assert done["kind"] == "posted" and LEAKY not in str(done)
    [row] = links(engine)
    assert (row["state"], row["off_confirmed"], row["url"]) == ("off", confirmed, "https://buy.stripe.com/test_1")
    assert stripe.calls() == [("POST", "/v1/payment_links"), ("POST", "/v1/payment_links/plink_1")]
    assert stripe.form(1) == [("active", "false")]
    assert stripe.header(1, "Idempotency-Key") == f"{row['idempotency_key']}-off"


def test_an_unknown_link_without_its_provider_id_goes_off_with_no_call(engine, stripe):
    switch_on_payments(engine)
    number = invoice(engine)
    stripe.answer(NO_ANSWER)
    make(engine, number)
    card, _ = _cancel(engine, number)
    assert rows(card)["Pay link"] == f"The Stripe pay link of {number} is switched off by this card."
    [row] = links(engine)
    assert (row["state"], row["off_confirmed"]) == ("off", False)
    assert len(stripe.requests) == 1  # the make only


def test_an_unknown_link_with_its_provider_id_goes_through_the_provider(engine, stripe):
    switch_on_payments(engine)
    number = invoice(engine)
    stripe.answer((200, {"id": "plink_9", "url": None}))
    make(engine, number)
    [row] = links(engine)
    assert (row["state"], row["provider_link_id"]) == ("unknown", "plink_9")
    stripe.answer((200, {"id": "plink_9", "active": False}))
    _cancel(engine, number)
    [row] = links(engine)
    assert (row["state"], row["off_confirmed"]) == ("off", True)
    assert stripe.calls()[-1] == ("POST", "/v1/payment_links/plink_9")


def test_a_paid_link_is_left_as_it_is(engine, stripe):
    number = _made(engine, stripe)
    [row] = links(engine)
    with engine.begin() as conn:  # the provider's payment was posted for this link
        t.set_link(conn, row["id"], row["provider_link_id"], row["url"], "paid", None, now())
    card, _ = _cancel(engine, number)
    assert "Pay link" not in rows(card)
    [row] = links(engine)
    assert (row["state"], row["off_confirmed"]) == ("paid", None)
    assert len(stripe.requests) == 1


def test_without_a_link_the_card_is_unchanged(engine, stripe):
    switch_on_payments(engine)
    number = invoice(engine)
    card, _ = _cancel(engine, number)
    assert "Pay link" not in rows(card)
    assert links(engine) == [] and stripe.requests == []


def test_the_preview_service_answers_the_live_link_and_its_words(engine, stripe):
    number = _made(engine, stripe)
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        out = call_service(ctx, "sales", "payments.preview_switch_off_link", {"invoice": number, "reason": "credited"})
        none = call_service(ctx, "sales", "payments.preview_switch_off_link",
                            {"invoice": "INV-2026-09999", "reason": "credited"})
    assert out == {"provider": "stripe", "state": "made",
                   "words": f"The Stripe pay link of {number} is switched off by this card."}
    assert none == {"provider": None, "state": None, "words": ""}


def test_outside_a_commit_the_switch_off_refuses(engine, stripe):
    number = _made(engine, stripe)
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        with pytest.raises(Refusal) as through_core:
            call_service(ctx, "sales", "payments.switch_off_link", {"invoice": number, "reason": "cancelled"})
        with pytest.raises(Refusal) as called_itself:
            link_off.switch_off_link(ctx, link_off.SwitchOffLinkIn(invoice=number, reason="cancelled"))
    assert through_core.value.code == called_itself.value.code == "service_outside_commit"
    assert [r["state"] for r in links(engine)] == ["made"]
