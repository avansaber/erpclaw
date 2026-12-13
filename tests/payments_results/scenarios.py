"""The payments writes for the checks that walk every write: the results card posts a card payment and its fee,
the hand-paid refund is recorded, and a refund of a payment these books never held is closed."""
from __future__ import annotations


def post_provider_results(request, engine):
    """Payments switched on and set up, a new open invoice, and one staged Stripe payment for it with its fee."""
    from decimal import Decimal

    from sqlalchemy import select

    from erpclaw_core import door
    from erpclaw_core import models as m
    from erpclaw_core.common import company_ctx, new_id, now

    from erpclaw_payments import tables as t

    owner = door.person(engine)
    done = None
    for action, fields in (("switch_on_plugin", {"plugin": "payments"}),
                           ("set_up_payments", {}),
                           ("create_invoice", {"customer": "Hooli",
                                               "items": [{"item": "Copper Wire", "quantity": "2"}]})):
        card = door.act(engine, action, fields, owner)
        if card["kind"] == "card":
            done = door.approve(engine, card["card_id"], card["digest"], owner)
            assert done["kind"] == "posted", done
    number = done["data"]["number"]
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        customer = conn.execute(select(m.party.c.id).where(
            m.party.c.company_id == ctx.company_id, m.party.c.kind == "customer",
            m.party.c.name == "Hooli")).scalar_one()
        link_id, moment = new_id(), now()
        conn.execute(t.link.insert().values(
            id=link_id, company_id=ctx.company_id, provider="stripe", invoice_number=number,
            customer_id=customer, currency=ctx.currency, amount="56.00", idempotency_key=new_id(),
            provider_link_id="plink_scenario", url="https://buy.stripe.com/test_scenario", state="paid",
            created_at=moment, changed_at=moment))
        conn.execute(t.finding.insert().values(
            id=new_id(), company_id=ctx.company_id, provider="stripe", kind="paid", object_id="cs_scenario",
            charge_id="ch_scenario", link_id=link_id, invoice_number=number, currency=ctx.currency,
            amount=Decimal("56.00"), fee=Decimal("1.92"), occurred_on=ctx.today, state="staged",
            staged_at=moment))
    return ({}, "Post the provider results.")


def record_hand_paid_refund(request, engine):
    """Payments switched on and set up, a new invoice paid by hand into the bank, and one staged Stripe refund
    of it with no paid result of its charge."""
    from decimal import Decimal

    from sqlalchemy import select

    from erpclaw_core import door
    from erpclaw_core.common import company_ctx, new_id, now

    from erpclaw_payments import tables as t
    from erpclaw_sales import tables as sales_tables

    owner = door.person(engine)
    number = None
    for action, fields in (("switch_on_plugin", {"plugin": "payments"}),
                           ("set_up_payments", {}),
                           ("create_invoice", {"customer": "Hooli",
                                               "items": [{"item": "Copper Wire", "quantity": "2"}]}),
                           ("record_payment", None)):
        if fields is None:
            with engine.connect() as conn:
                ctx = company_ctx(conn)
                total = conn.execute(select(sales_tables.invoice.c.total).where(
                    sales_tables.invoice.c.company_id == ctx.company_id,
                    sales_tables.invoice.c.number == number)).scalar_one()
            fields = {"invoice": number, "amount": format(Decimal(total), "f"), "method": "check",
                      "account": "1100"}
        card = door.act(engine, action, fields, owner)
        if card["kind"] == "card":
            done = door.approve(engine, card["card_id"], card["digest"], owner)
            assert done["kind"] == "posted", done
            if action == "create_invoice":
                number = done["data"]["number"]
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        conn.execute(t.finding.insert().values(
            id=new_id(), company_id=ctx.company_id, provider="stripe", kind="refund", object_id="re_scenario",
            charge_id="ch_hand_scenario", link_id=None, invoice_number=number, currency=ctx.currency,
            amount=Decimal("20.00"), fee=None, occurred_on=ctx.today, state="staged", staged_at=now()))
    return ({"invoice": number}, "Record the refund of the invoice paid by hand.")


def close_provider_result(request, engine):
    """Payments switched on and set up, and one staged Stripe refund of a charge no paid result names, with no
    invoice."""
    from decimal import Decimal

    from erpclaw_core import door
    from erpclaw_core.common import company_ctx, new_id, now

    from erpclaw_payments import tables as t

    owner = door.person(engine)
    for action, fields in (("switch_on_plugin", {"plugin": "payments"}), ("set_up_payments", {})):
        card = door.act(engine, action, fields, owner)
        if card["kind"] == "card":
            done = door.approve(engine, card["card_id"], card["digest"], owner)
            assert done["kind"] == "posted", done
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        conn.execute(t.finding.insert().values(
            id=new_id(), company_id=ctx.company_id, provider="stripe", kind="refund", object_id="re_close_scenario",
            charge_id="ch_outside_scenario", link_id=None, invoice_number=None, currency=ctx.currency,
            amount=Decimal("25.00"), fee=None, occurred_on=ctx.today, state="staged", staged_at=now()))
    return ({"refund": "re_close_scenario"}, "Close the refund of a card payment these books never held.")


MONEY_SCENARIOS = {"post_provider_results": post_provider_results,
                   "record_hand_paid_refund": record_hand_paid_refund}
NO_MONEY_SCENARIOS = {"close_provider_result": close_provider_result}
# The close sets only the staged row's state.
NO_MONEY_UPDATES = {"close_provider_result": {"pay_finding": ("state",)}}
