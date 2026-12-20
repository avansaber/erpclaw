"""One account's role, checked in one place.

The check is core's (`accounts.check_role`), shared with core's account
writer. `change_account` and the chart's services call it through
`check_role` here, so every caller refuses the same rows with the same words.
"""
from __future__ import annotations

from erpclaw_core import accounts
from erpclaw_core.common import Ctx
from erpclaw_core.ledger import ROLE_WORDS


def _role_words(role: str) -> str:
    """A role in the owner's words, or its name when it has none."""
    return ROLE_WORDS.get(role, role)


def check_role(ctx: Ctx, account: dict, role: str) -> str:
    """The stripped role after core's role checks: the account is a leaf and not frozen; the role is one the
    books know; the role's root and side fit the account; no other live leaf holds a role only one may hold."""
    return accounts.check_role(ctx, account, role)
