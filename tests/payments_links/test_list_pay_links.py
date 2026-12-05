"""list_pay_links: every link in the order made, its URL only while it is made or paid."""
from __future__ import annotations

from erpclaw_core import door

from pay_links_support import NO_ANSWER, invoice, made_answer, make, owner, play, stripe, switch_on_payments  # noqa: F401

URL = "https://buy.stripe.com/test_1"


def _list(engine, **fields):
    out = door.act(engine, "list_pay_links", fields, owner(engine))
    assert out["kind"] == "read", out
    return out


def test_an_unknown_and_an_off_link_show_no_url_and_a_made_one_shows_its_url(engine, stripe):
    switch_on_payments(engine)
    assert _list(engine)["data"] == {"links": []}
    off, unknown, made = invoice(engine, "1"), invoice(engine, "2"), invoice(engine, "3")
    stripe.answer(made_answer("plink_off", "https://buy.stripe.com/test_off"))
    make(engine, off)
    stripe.answer(NO_ANSWER)
    make(engine, unknown)
    stripe.answer(made_answer())
    make(engine, made)
    stripe.answer((200, {"id": "plink_off", "active": False}))
    play(engine, "cancel_invoice", {"invoice": off})
    out = _list(engine)
    assert out["data"]["links"] == [
        {"provider": "stripe", "invoice": off, "state": "off", "amount": "28.00", "currency": "USD", "url": ""},
        {"provider": "stripe", "invoice": unknown, "state": "unknown", "amount": "56.00", "currency": "USD",
         "url": ""},
        {"provider": "stripe", "invoice": made, "state": "made", "amount": "84.00", "currency": "USD", "url": URL},
    ]
    assert out["text"].splitlines() == [
        "Pay links: 3.",
        f"  {off} Stripe off 28.00 USD",
        f"  {unknown} Stripe unknown 56.00 USD",
        f"  {made} Stripe made 84.00 USD {URL}",
    ]
    assert [(a["value"], a["of"]) for a in out["amounts"]] == [("28.00", off), ("56.00", unknown), ("84.00", made)]


def test_the_list_of_one_invoice(engine, stripe):
    switch_on_payments(engine)
    first, second = invoice(engine, "1"), invoice(engine, "2")
    stripe.answer(NO_ANSWER, NO_ANSWER)
    make(engine, first)
    make(engine, second)
    out = _list(engine, invoice=second.lower())
    assert [link["invoice"] for link in out["data"]["links"]] == [second]
    assert _list(engine, invoice="INV-2026-09999")["data"] == {"links": []}
