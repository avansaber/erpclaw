"""When a Stripe payout is final, and the transfer a posted payout went out as.

Stripe's payout status "changes to paid if the transaction succeeds, or to failed or canceled (within 5 business
days). Some payouts that fail might initially show as paid, then change to failed." (Stripe's API reference, the
payout object, `status`.) So a paid payout is final only once that window has passed: the day after the 5th business
day after its arrival. Business days here are Monday to Friday; a bank holiday can stretch Stripe's window, and a
payout read as failed after it posted is still reversed by the results card.

The results card posts a payout only once it is final; until then the card shows it with words. The check reads a
payout in the books' currency again until it is final, so a payout that turns from paid to failed inside the window
is closed before it posts. A payout in another currency never posts here, so its window holds nothing.
"""
from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx
from erpclaw_core.money import to_decimal

FAILURE_WINDOW = 5  # Stripe's business days in which a paid payout can still fail
TRANSFER = "transfer"  # the voucher type of the transfer a payout posts as


def final_on(arrival: date) -> date:
    """The first day a paid payout that arrived on `arrival` is final: the day after the 5th business day after
    its arrival."""
    day, left = arrival, FAILURE_WINDOW
    while left:
        day += timedelta(days=1)
        if day.weekday() < 5:
            left -= 1
    return day + timedelta(days=1)


def is_final(arrival: date | None, today: date) -> bool:
    """Whether a paid payout with this arrival day is final on `today`; one with no arrival day is."""
    return arrival is None or final_on(arrival) <= today


def posted_transfer(ctx: Ctx, number: str | None) -> dict | None:
    """The transfer a posted payout went out as, while it stands: {"posting_id", "number", "bank_id"}, the bank
    being the account its debit line names. None when the books hold no such transfer, or it is reversed."""
    if not number:
        return None
    posting = m.posting
    found = ctx.conn.execute(select(posting.c.id).where(
        posting.c.company_id == ctx.company_id, posting.c.voucher_type == TRANSFER,
        posting.c.voucher_id == number)).scalar()
    if found is None:
        return None
    if ctx.conn.execute(select(posting.c.id).where(
            posting.c.company_id == ctx.company_id, posting.c.reverses_posting_id == found)).first() is not None:
        return None
    entry = m.ledger_entry
    lines = ctx.conn.execute(select(entry.c.account_id, entry.c.debit).where(
        entry.c.company_id == ctx.company_id, entry.c.posting_id == found).order_by(entry.c.line_no)).all()
    banks = [account for account, debit in lines if to_decimal(debit) > 0]
    if len(banks) != 1:
        return None
    return {"posting_id": found, "number": number, "bank_id": banks[0]}
