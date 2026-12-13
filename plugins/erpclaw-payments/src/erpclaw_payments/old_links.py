"""The Stripe pay links made before the currency fix that still ask Stripe for the old amount.

Before the fix, a pay link asked Stripe for the books' amount in the books' places, not in Stripe's minor units
(`stripe_currencies`). For TWD, ISK and UGX, which the books keep in whole units, that asked for 100 times too
little: a 1,200 TWD invoice asked for 1200 minor units, which Stripe reads as 12.00 TWD. For MGA, which the books
keep at two places and Stripe takes in whole units, it asked for 100 times too much. Every other currency asked for
the right amount. Such a link stays live at Stripe after the update, so a customer who pays it pays the wrong
amount.

The line is the update that took these books' payments branch across the fix (`payments_0002`): the owner's update
records each branch's revision before and after it. Books that hold no such update record never ran the old code
after the fix's day, the day the fix was made; a link made before that day was made by the old code, whichever way
the books came to this one. A Stripe link in one of the four currencies that is still open (made or not confirmed
yet) and was made before the line is shown with words on the payments card, the lists and the daily line, until
the owner closes it with close_pay_link. Read only; nothing here calls out.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx
from erpclaw_core.money import MINOR_UNITS, fmt

from . import tables as t
from .stripe_currencies import rule

# The currencies whose Stripe amounts the old scale got wrong, as the fix's migration names them.
OLD_SCALE = ("TWD", "ISK", "UGX", "MGA")
# The payments branch's revisions from before the fix.
BEFORE_FIX = ("payments_0001",)
# The day the fix was made: no release of ERPClaw had it before.
FIX_DAY = datetime(2026, 12, 12, tzinfo=timezone.utc)
# The link states that are still open at Stripe: made, or not confirmed yet.
OPEN = ("unknown", "made")
CLOSE_TOOL = "close_pay_link"
MAKE_TOOL = "make_pay_link"


def _crossed(detail: str | None) -> bool:
    """Whether one update record took the payments branch from before the fix to after it."""
    try:
        data = json.loads(detail) if detail else None
    except ValueError:
        return False
    plugins = data.get("plugins") if isinstance(data, dict) else None
    step = plugins.get("payments") if isinstance(plugins, dict) else None
    if not isinstance(step, list) or len(step) != 2:
        return False
    return step[0] in BEFORE_FIX and step[1] is not None and step[1] not in BEFORE_FIX


def fix_line(ctx: Ctx) -> datetime:
    """When these books took the currency fix: the first update that took their payments branch across it, else the
    fix's day."""
    for at, detail in ctx.conn.execute(select(m.audit_log.c.at, m.audit_log.c.detail).where(
            m.audit_log.c.company_id == ctx.company_id, m.audit_log.c.action == "update_books").order_by(
                m.audit_log.c.at, m.audit_log.c.id)).all():
        if _crossed(detail):
            return _aware(at)
    return FIX_DAY


def asks(amount: str, currency: str) -> str:
    """What a link made before the fix asks Stripe for, as Stripe reads it: the books' amount in the books' places,
    read at Stripe's own. 1200 TWD asked for 1200, which is 12.00 TWD; 45,000.00 MGA asked for 4500000, which is
    4,500,000 MGA."""
    code = currency.upper()
    places, whole_only = rule(code)
    sent = Decimal(amount).scaleb(MINOR_UNITS[code])
    value = sent.scaleb(-places)
    shown = 0 if whole_only and value == value.to_integral_value() else places
    return f"{value:,.{shown}f} {code}"


def words(row: dict) -> str:
    """The words of one old link: it, its invoice, what it asks Stripe for and the right amount, and the way out."""
    named = f"Pay link {row['provider_link_id']}" if row["provider_link_id"] else "Pay link"
    right = f"{fmt(Decimal(row['amount']), row['currency'])} {row['currency']}"
    return (f"{named} for {row['invoice_number']} asks Stripe for {asks(row['amount'], row['currency'])}, not "
            f"{right} (made before the currency fix). Close it with {CLOSE_TOOL} and send a new link with "
            f"{MAKE_TOOL}.")


def waiting(ctx: Ctx, invoice: str | None = None) -> list[dict]:
    """The open Stripe links made before the fix in TWD, ISK, UGX or MGA, in the order made, for one invoice or all:
    each {"id", "provider", "invoice", "link", "words"}."""
    query = select(t.link).where(
        t.link.c.company_id == ctx.company_id, t.link.c.provider == "stripe",
        t.link.c.currency.in_(OLD_SCALE), t.link.c.state.in_(OPEN))
    if invoice is not None:
        query = query.where(t.link.c.invoice_number == invoice)
    rows = [dict(row) for row in ctx.conn.execute(query.order_by(t.link.c.created_at, t.link.c.id)).mappings()]
    if not rows:  # most books: no open link in these currencies, so the update records are not read
        return []
    line = fix_line(ctx)
    return [{"id": row["id"], "provider": row["provider"], "invoice": row["invoice_number"],
             "link": row["provider_link_id"], "words": words(row)}
            for row in rows if _aware(row["created_at"]) < line]


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
