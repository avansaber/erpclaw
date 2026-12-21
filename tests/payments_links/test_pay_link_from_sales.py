"""The payments filler takes the invoice's facts from the sales app's service, and its link shows wherever it did:
in a read, on the mail card, in the invoice document and in the sent mail, for an open, a paid, a cancelled and a
credited invoice."""
from __future__ import annotations

from dataclasses import replace

import pytest
from sqlalchemy import event, select

from erpclaw_core import door, models as m, setup
from erpclaw_core.approval_scope import running_app
from erpclaw_core.common import company_ctx, now
from erpclaw_core.payment_link import link_for
from erpclaw_core.plugins import REGISTRY, disable_plugin
from erpclaw_payments import tables as t
from erpclaw_sales import tables as sales_tables

from pay_links_support import invoice, links, made_answer, make, play, rows, stripe, switch_on_payments  # noqa: F401

URL = "https://buy.stripe.com/test_1"
NUMBERS = "sales.voucher_numbers"


def _invoice_row(engine, number):
    with engine.connect() as conn:
        return conn.execute(select(sales_tables.invoice.c.id, sales_tables.invoice.c.company_id).where(
            sales_tables.invoice.c.number == number)).one()


def _slot(engine, number):
    row = _invoice_row(engine, number)
    with engine.connect() as conn:
        return link_for(company_ctx(conn, company_id=row.company_id), row.id)


def _made(engine, stripe) -> str:
    switch_on_payments(engine)
    number = invoice(engine)
    stripe.answer(made_answer())
    make(engine, number)
    return number


def _spy(monkeypatch) -> list[tuple[str | None, str | None]]:
    """Each call of the sales service: (the app it runs as, the invoice id it asked)."""
    asked = []
    service = REGISTRY.services[NUMBERS]

    def fn(ctx, inp):
        asked.extend((running_app(), pair.voucher_id) for pair in inp.pairs)
        return service.fn(ctx, inp)

    monkeypatch.setitem(REGISTRY.services, NUMBERS, replace(service, fn=fn))
    return asked


def _document(engine, number) -> dict:
    return door.act(engine, "get_invoice_document", {"invoice": number, "format": "html"}, door.person(engine))


def test_the_link_is_found_through_the_sales_service_everywhere(engine, stripe, monkeypatch):
    number = _made(engine, stripe)
    invoice_id = _invoice_row(engine, number).id
    asked = _spy(monkeypatch)
    owner = door.person(engine)

    assert _slot(engine, number) == {"provider": "stripe", "url": URL, "state": "made"}
    assert [app for app, found in asked if found == invoice_id] == ["sales"]

    asked.clear()
    document = _document(engine, number)
    assert document["data"]["pay_link"] == {"provider": "stripe", "url": URL}
    assert URL in document["data"]["html"]
    assert ("sales", invoice_id) in asked

    asked.clear()
    card = door.act(engine, "email_invoice", {"invoice": number}, owner)
    assert rows(card)["Pay link"] == f"{URL} (Stripe): the mail and its PDF show it"
    assert ("sales", invoice_id) in asked

    asked.clear()
    done = door.approve(engine, card["card_id"], card["digest"], owner)
    assert done["kind"] == "posted", done
    assert ("sales", invoice_id) in asked
    with engine.connect() as conn:
        body = conn.execute(select(m.outbox.c.body).where(m.outbox.c.subject.like(f"%{number}%"))).scalar_one()
    assert body.endswith(f"\nPay online: {URL}"), body


@pytest.mark.parametrize("action", ["record_payment", "cancel_invoice", "create_credit_note"])
def test_a_paid_cancelled_or_credited_invoice_loses_its_link_as_before(engine, stripe, action):
    number = _made(engine, stripe)
    total = _document(engine, number)["data"]["total"]
    fields = {"record_payment": {"invoice": number, "amount": total},
              "cancel_invoice": {"invoice": number},
              "create_credit_note": {"invoice": number, "everything": True}}[action]
    stripe.answer((200, {"id": "plink_1", "active": False}))
    card, _ = play(engine, action, fields)
    assert "switched off" in rows(card)["Pay link"]
    [link] = links(engine)
    assert link["state"] == "off"
    assert _slot(engine, number) is None
    document = _document(engine, number)
    assert "pay_link" not in document["data"] and URL not in str(document)

    # the slot follows the link's own state, not the invoice's: a link still marked made shows as it did
    with engine.begin() as conn:
        t.set_link(conn, link["id"], link["provider_link_id"], link["url"], "made", None, now())
    assert _slot(engine, number) == {"provider": "stripe", "url": URL, "state": "made"}
    assert _document(engine, number)["data"]["pay_link"] == {"provider": "stripe", "url": URL}


@pytest.mark.postgres_only("more than one company in one books file")
def test_a_second_company_gets_no_link_for_the_first_ones_invoice(engine, stripe):
    number = _made(engine, stripe)
    invoice_id = _invoice_row(engine, number).id
    setup.create_company(engine, "Other Books")
    with engine.connect() as conn:
        assert link_for(company_ctx(conn, company_name="Other Books"), invoice_id) is None
    assert _slot(engine, number)["url"] == URL


def test_with_payments_off_the_sales_service_is_not_asked(engine, stripe, monkeypatch):
    number = _made(engine, stripe)
    with engine.begin() as conn:
        disable_plugin(conn, "payments")
    asked = _spy(monkeypatch)
    assert _slot(engine, number) is None
    assert asked == []
    assert "pay_link" not in _document(engine, number)["data"]


def _pay_another_invoice(engine) -> None:
    other = invoice(engine, "1")
    play(engine, "record_payment", {"invoice": other, "amount": _document(engine, other)["data"]["total"]})


def _slot_statements(engine, number) -> list[tuple[str, int]]:
    """Each statement of one slot read, with the number of its parameters."""
    seen = []

    def keep(conn, cursor, statement, parameters, context, executemany):
        seen.append((statement, len(parameters)))

    event.listen(engine, "before_cursor_execute", keep)
    try:
        assert _slot(engine, number)["url"] == URL
    finally:
        event.remove(engine, "before_cursor_execute", keep)
    return seen


def test_the_filler_statements_do_not_grow_with_the_number_of_payments(engine, stripe):
    number = _made(engine, stripe)
    _pay_another_invoice(engine)
    _slot(engine, number)  # anything read once and kept is read here
    few = _slot_statements(engine, number)
    for _ in range(3):
        _pay_another_invoice(engine)
    assert _slot_statements(engine, number) == few
