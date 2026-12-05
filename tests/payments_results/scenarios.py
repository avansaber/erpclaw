"""The results card for the checks that walk every write: it posts a card payment and its fee."""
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


MONEY_SCENARIOS = {"post_provider_results": post_provider_results}
