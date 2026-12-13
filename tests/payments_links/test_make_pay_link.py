"""The make_pay_link card: a preview that calls no one, one Stripe call at approval, and its refusals."""
from __future__ import annotations

import json

import pytest
from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core.common import now
from erpclaw_payments import providers
from erpclaw_payments import tables as t

from pay_links_support import (NO_ANSWER, invoice, links, made_answer, make, owner, play, rows,  # noqa: F401
                           stripe, switch_on_payments)

URL = "https://buy.stripe.com/test_1"
LEAKY = "No such thing: rk_live_words_of_the_provider"


def _card(engine, number, provider="stripe"):
    return door.act(engine, "make_pay_link", {"invoice": number, "provider": provider}, owner(engine))


def _operation_key(engine, card_id):
    with engine.connect() as conn:
        return conn.execute(select(m.approval.c.operation_key).where(m.approval.c.id == card_id)).scalar_one()


def test_a_made_link_sends_one_form_with_its_key_and_keeps_the_answer_url(engine, stripe):
    switch_on_payments(engine)
    number = invoice(engine)
    card = _card(engine, number)
    assert card["kind"] == "card", card
    assert stripe.requests == []  # the preview calls out to no one
    assert card["title"] == "Make a pay link"
    assert rows(card)["Company"] == "Stark Manufacturing"  # every card names the company
    assert {label: value for label, value in rows(card).items() if label != "Company"} == {
        "Invoice": f"{number} for Hooli, 56.00 USD open", "Amount": "56.00 USD", "Provider": "Stripe",
        "Terms": "One payment, by card only. The link switches off when the invoice is cancelled, credited or "
                 "paid another way."}
    assert {r["label"]: r["amounts"] for r in card["rows"] if r["label"] != "Company"} == {
        "Invoice": ["56.00"], "Amount": ["56.00"], "Provider": [], "Terms": []}
    assert card["books"] == [] and card["filled_in"] == []
    stripe.answer(made_answer())
    done = door.approve(engine, card["card_id"], card["digest"], owner(engine))
    assert done["kind"] == "posted", done
    assert done["data"] == {"provider": "stripe", "invoice": number, "state": "made", "url": URL}
    assert done["ledger"] == []
    key = f"erpclaw-{_operation_key(engine, card['card_id'])}"
    assert stripe.calls() == [("POST", "/v1/payment_links")]
    assert stripe.header(0, "Idempotency-Key") == key
    assert stripe.form(0) == [
        ("line_items[0][price_data][currency]", "usd"),
        ("line_items[0][price_data][product_data][name]", f"Invoice {number}"),
        ("line_items[0][price_data][unit_amount]", "5600"),
        ("line_items[0][quantity]", "1"),
        ("restrictions[completed_sessions][limit]", "1"),
        ("payment_method_types[0]", "card"),
        ("metadata[erpclaw_invoice]", number),
        ("metadata[erpclaw_key]", key),
        ("payment_intent_data[metadata][erpclaw_invoice]", number),
    ]
    [row] = links(engine)
    assert (row["provider"], row["invoice_number"], row["amount"], row["currency"], row["idempotency_key"],
            row["provider_link_id"], row["url"], row["state"], row["off_confirmed"]) == (
        "stripe", number, "56.00", "USD", key, "plink_1", URL, "made", None)


def test_no_answer_commits_an_unknown_link_and_a_second_card_refuses(engine, stripe):
    switch_on_payments(engine)
    number = invoice(engine)
    stripe.answer(NO_ANSWER)
    _, done = make(engine, number)
    assert done["data"] == {"provider": "stripe", "invoice": number, "state": "unknown", "url": ""}
    assert "the answer was lost; the next check of payments settles it" in done["text"]
    [row] = links(engine)
    assert (row["state"], row["provider_link_id"], row["url"]) == ("unknown", None, None)
    again = _card(engine, number)
    assert (again["kind"], again["code"]) == ("refusal", "pay_link_exists"), again
    assert again["text"] == f"{number} has a Stripe pay link already; check payments to confirm it."
    assert len(stripe.requests) == 1


def test_a_server_error_is_no_answer_too(engine, stripe):
    switch_on_payments(engine)
    number = invoice(engine)
    stripe.answer((500, {"error": {"message": LEAKY}}))
    _, done = make(engine, number)
    assert done["data"]["state"] == "unknown" and LEAKY not in json.dumps(done)
    assert [r["state"] for r in links(engine)] == ["unknown"]


def test_a_failed_link_allows_a_new_one_with_a_new_key(engine, stripe):
    switch_on_payments(engine)
    number = invoice(engine)
    stripe.answer(NO_ANSWER)
    make(engine, number)
    [first] = links(engine)
    with engine.begin() as conn:  # the next check of payments found no link at Stripe
        t.set_link(conn, first["id"], None, None, "failed", None, now())
    stripe.answer(made_answer("plink_2", "https://buy.stripe.com/test_2"))
    _, done = make(engine, number)
    assert done["data"]["state"] == "made"
    assert [(r["state"], r["provider_link_id"]) for r in links(engine)] == [("failed", None), ("made", "plink_2")]
    assert stripe.header(0, "Idempotency-Key") != stripe.header(1, "Idempotency-Key")


def test_a_restart_after_stripes_answer_leaves_no_row_and_the_second_approval_sends_the_same_key(
        engine, stripe, monkeypatch):
    switch_on_payments(engine)
    number = invoice(engine)
    card = _card(engine, number)
    real = t.set_link
    stops = []

    def stop_once(*args, **kwargs):
        if not stops:
            stops.append(1)
            raise RuntimeError("the server stopped")
        return real(*args, **kwargs)

    monkeypatch.setattr(t, "set_link", stop_once)
    stripe.answer(made_answer())
    with pytest.raises(RuntimeError):
        door.approve(engine, card["card_id"], card["digest"], owner(engine))
    assert links(engine) == []
    stripe.answer(made_answer())  # Stripe keeps its answer for the key and gives the same link back
    done = door.approve(engine, card["card_id"], card["digest"], owner(engine))
    assert done["kind"] == "posted", done
    assert done["data"]["url"] == URL
    assert len(stripe.requests) == 2
    assert stripe.header(0, "Idempotency-Key") == stripe.header(1, "Idempotency-Key")
    assert stripe.form(0) == stripe.form(1)
    assert [(r["state"], r["provider_link_id"]) for r in links(engine)] == [("made", "plink_1")]


@pytest.mark.parametrize("status, code, text", [
    (401, "key_refused", None),
    (403, "key_refused", None),
    (429, "rate_limited", None),
    (400, "provider_refused", "Stripe refused the pay link; nothing was saved."),
])
def test_a_refusing_answer_refuses_with_nothing_saved_and_none_of_its_words(engine, stripe, status, code, text):
    switch_on_payments(engine)
    number = invoice(engine)
    card = _card(engine, number)
    stripe.answer((status, {"error": {"message": LEAKY, "type": "invalid_request_error"}}))
    out = door.approve(engine, card["card_id"], card["digest"], owner(engine))
    assert (out["kind"], out["code"]) == ("refusal", code), out
    if text is not None:
        assert out["text"].endswith(text), out["text"]
    assert "rk_live" not in json.dumps(out) and LEAKY not in json.dumps(out)
    assert links(engine) == []


def test_a_cancelled_invoice_refuses_invoice_not_open(engine, stripe):
    switch_on_payments(engine)
    number = invoice(engine)
    play(engine, "cancel_invoice", {"invoice": number})
    out = _card(engine, number)
    assert (out["kind"], out["code"]) == ("refusal", "invoice_not_open"), out
    assert out["text"] == f"{number} is not open, so it takes no pay link."
    missing = _card(engine, "INV-2026-09999")
    assert missing["code"] == "invoice_not_open"
    assert stripe.requests == []


def test_a_provider_whose_links_module_is_not_here_refuses_provider_unavailable(engine, stripe, monkeypatch):
    switch_on_payments(engine)
    number = invoice(engine)
    monkeypatch.delitem(providers.PROVIDER_MODULES, "paypal", raising=False)
    out = _card(engine, number, "paypal")
    assert (out["kind"], out["code"]) == ("refusal", "provider_unavailable"), out
    assert out["text"] == "PayPal pay links are not available here; make the link with Stripe instead."
    assert stripe.requests == [] and links(engine) == []
    assert _card(engine, number, "stripe")["kind"] == "card"


def test_the_invoice_is_found_as_the_person_says_it(engine, stripe):
    switch_on_payments(engine)
    number = invoice(engine)
    stripe.answer(made_answer())
    _, done = make(engine, f" {number.lower()} ")
    assert done["data"]["invoice"] == number
