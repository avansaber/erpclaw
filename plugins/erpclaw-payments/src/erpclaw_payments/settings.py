"""Each provider's settings, and the shared provider fee and chargeback accounts.

`set_up_payments` writes the settings; the posting cards read them through
`setting`, and find the fee and chargeback accounts through `role_account`.
"""
from __future__ import annotations

from sqlalchemy import select

from erpclaw_core import ledger
from erpclaw_core.common import Ctx, Refusal

from . import tables as t

PROVIDERS = ("stripe", "paypal")
PROVIDER_WORDS = {"stripe": "Stripe", "paypal": "PayPal"}


def setting(ctx: Ctx, provider: str) -> dict:
    """The provider's settings row: its clearing account, its payout account and its test mode."""
    words = PROVIDER_WORDS.get(provider)
    if words is None:
        raise ValueError(f"unknown provider {provider!r}: say stripe or paypal")
    row = ctx.conn.execute(select(t.setting).where(
        t.setting.c.company_id == ctx.company_id, t.setting.c.provider == provider)).mappings().first()
    if row is None:
        raise Refusal(f"Online payments for {words} are not set up. Run set_up_payments.",
                      "payments_not_set_up")
    return dict(row)


def role_words(role: str) -> str:
    """A role in the person's words: the shared words, else its name with spaces."""
    return ledger.ROLE_WORDS.get(role, role.replace("_", " "))


def role_account(ctx: Ctx, role: str) -> dict:
    """The books' account with this provider role, in the person's words when none or two hold it."""
    try:
        return ledger.account_by_type(ctx, role)
    except Refusal as exc:
        if exc.code == f"no_{role}_account":
            raise Refusal(f"These books have no {role_words(role)} account. Run set_up_payments, or give an "
                          f"account the role with change_account.", exc.code) from None
        if exc.code == f"several_{role}_accounts":
            raise Refusal(f"These books have more than one {role_words(role)} account; say which one.",
                          exc.code) from None
        raise
