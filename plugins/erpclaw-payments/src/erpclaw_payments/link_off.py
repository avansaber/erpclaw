"""Switching an invoice's pay link off, for the cards that cancel, credit, change or settle it another way.

Two services, a read for the caller's preview and a write for its approved
commit. The write never refuses for a provider's answer and never fails the
caller's card: a switch-off the provider did not confirm stays unconfirmed,
and the next check of payments tries it again.
"""
from __future__ import annotations

from pydantic import Field
from sqlalchemy import select

from erpclaw_core.approvals import committing
from erpclaw_core.common import Ctx, Refusal, audit, now
from erpclaw_core.contracts import Service, ServiceModel
from erpclaw_core.plugin_text import say

from . import providers
from . import tables as t
from .links import issued_number

LIVE = ("unknown", "made")


class SwitchOffLinkIn(ServiceModel):
    invoice: str = Field(min_length=1, max_length=40)
    reason: str = Field(min_length=1, max_length=60)


class PreviewSwitchOffLinkOut(ServiceModel):
    provider: str | None = None
    state: str | None = None
    words: str = ""


class SwitchOffLinkOut(ServiceModel):
    switched_off: bool
    provider: str | None = None
    confirmed: bool


def _live(ctx: Ctx, invoice: str) -> dict | None:
    """The invoice's live link (unknown or made), or None."""
    row = ctx.conn.execute(select(t.link).where(
        t.link.c.company_id == ctx.company_id, t.link.c.invoice_number == issued_number(invoice),
        t.link.c.state.in_(LIVE)).order_by(t.link.c.created_at, t.link.c.id).limit(1)).mappings().first()
    return None if row is None else dict(row)


def preview_switch_off_link(ctx: Ctx, inp: SwitchOffLinkIn) -> dict:
    """The invoice's live link and the caller's card words for it; nulls and no words without one."""
    live = _live(ctx, inp.invoice)
    if live is None:
        return {"provider": None, "state": None, "words": ""}
    words = (f"The {providers.title(live['provider'])} pay link of {live['invoice_number']} is switched off "
             "by this card.")
    return {"provider": live["provider"], "state": live["state"], "words": words}


def switch_off_link(ctx: Ctx, inp: SwitchOffLinkIn) -> dict:
    """Switch the invoice's live link off, inside the caller's approved commit."""
    if committing(ctx) is None:
        raise Refusal(say("plugin_boundary_failed"), "service_outside_commit")
    live = _live(ctx, inp.invoice)
    if live is None:
        return {"switched_off": False, "provider": None, "confirmed": False}
    link_id = live["provider_link_id"]
    t.set_link(ctx.conn, live["id"], link_id, live["url"], "off", False, now())
    confirmed = link_id is not None and providers.links_module(live["provider"]).switch_off(ctx, link_id) is True
    if confirmed:
        t.set_link(ctx.conn, live["id"], link_id, live["url"], "off", True, now())
    audit(ctx, "switch_off_link", "pay_link", live["id"],
          detail={"invoice": live["invoice_number"], "reason": inp.reason, "confirmed": confirmed})
    return {"switched_off": True, "provider": live["provider"], "confirmed": confirmed}


SERVICES = [
    Service("preview_switch_off_link", "read", SwitchOffLinkIn, PreviewSwitchOffLinkOut, preview_switch_off_link),
    Service("switch_off_link", "write", SwitchOffLinkIn, SwitchOffLinkOut, switch_off_link),
]
