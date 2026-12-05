"""The invoice's pay link slot: a made link fills it, on the invoice mail too; an unknown link, no link and
payments switched off leave it empty."""
from __future__ import annotations

from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.payment_link import link_for
from erpclaw_core.plugins import disable_plugin
from erpclaw_payments import links as payment_links
from erpclaw_sales import tables as sales_tables

from pay_links_support import NO_ANSWER, invoice, made_answer, make, play, rows, stripe, switch_on_payments  # noqa: F401

URL = "https://buy.stripe.com/test_1"


def _invoice_id(engine, number):
    with engine.connect() as conn:
        return conn.execute(select(sales_tables.invoice.c.id).where(
            sales_tables.invoice.c.number == number)).scalar_one()


def _slot(engine, number):
    with engine.connect() as conn:
        return link_for(company_ctx(conn), _invoice_id(engine, number))


def test_a_made_link_fills_the_slot(engine, stripe):
    switch_on_payments(engine)
    number = invoice(engine)
    assert _slot(engine, number) is None
    stripe.answer(made_answer())
    make(engine, number)
    assert _slot(engine, number) == {"provider": "stripe", "url": URL, "state": "made"}


def test_an_unknown_link_leaves_the_slot_empty(engine, stripe):
    switch_on_payments(engine)
    number = invoice(engine)
    stripe.answer(NO_ANSWER)
    make(engine, number)
    assert _slot(engine, number) is None


def test_payments_switched_off_leaves_the_slot_empty(engine, stripe):
    switch_on_payments(engine)
    number = invoice(engine)
    stripe.answer(made_answer())
    make(engine, number)
    with engine.begin() as conn:
        disable_plugin(conn, "payments")
    assert _slot(engine, number) is None


def test_an_invoice_the_books_do_not_hold_has_no_link(engine, stripe):
    switch_on_payments(engine)
    with engine.connect() as conn:
        assert payment_links.payment_link_fn(company_ctx(conn), "no-such-invoice") is None


def test_the_invoice_mail_carries_the_made_link_through_its_approval(engine, stripe):
    switch_on_payments(engine)
    number = invoice(engine)
    stripe.answer(made_answer())
    make(engine, number)
    card, _ = play(engine, "email_invoice", {"invoice": number})
    assert rows(card)["Pay link"] == f"{URL} (Stripe): the mail and its PDF show it"
    with engine.connect() as conn:
        body = conn.execute(select(m.outbox.c.body).where(m.outbox.c.subject.like(f"%{number}%"))).scalar_one()
    assert body.endswith(f"\nPay online: {URL}"), body


def test_the_slot_is_given_as_a_list_of_pairs():
    assert payment_links.SLOT_FILLERS == [("payment_link", payment_links.payment_link_fn)]
