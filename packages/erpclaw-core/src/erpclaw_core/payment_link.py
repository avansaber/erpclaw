"""An invoice's pay link, from whichever plugin fills the payment_link slot.

The slot's filler answers the link for an invoice, or nothing when the
invoice has none. An empty slot is the guard: with no filler enabled the
link is simply absent, and every caller shows the invoice without one.
"""
from __future__ import annotations

import re
from urllib.parse import urlsplit

from .approval_scope import _running_as, slot_call
from .common import Ctx
from .manifest import NAME
from .plugins import EmptySlot, REGISTRY, enabled_plugins

_PROVIDER = re.compile(f"^{NAME}$")
_KEYS = ("provider", "url", "state")
URL_MAX = 2048
STATE_MAX = 20


def _fault(found: object) -> ValueError:
    return ValueError(f"a payment_link filler answers None or {dict.fromkeys(_KEYS)}, not {found!r}")


def link_for(ctx: Ctx, invoice_id: str) -> dict | None:
    """The invoice's pay link as {"provider", "url", "state"}, or None when no
    enabled plugin fills the slot or the filler has no link for it. Any other
    answer from the filler is a fault (ValueError)."""
    try:
        owner, fn = REGISTRY.slot_filler("payment_link", enabled_plugins(ctx.conn))
    except EmptySlot:
        return None
    with _running_as(owner, company_id=ctx.company_id, slot_ctx=ctx), slot_call(ctx, owner):
        found = fn(ctx, invoice_id)
    if found is None:
        return None
    if not isinstance(found, dict) or set(found) != set(_KEYS):
        raise _fault(found)
    provider, url, state = found["provider"], found["url"], found["state"]
    if not isinstance(provider, str) or not _PROVIDER.fullmatch(provider):
        raise _fault(found)
    if not isinstance(url, str) or len(url) > URL_MAX:
        raise _fault(found)
    try:
        parts = urlsplit(url)
    except ValueError:
        raise _fault(found) from None
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        raise _fault(found)
    if not isinstance(state, str) or len(state) > STATE_MAX:
        raise _fault(found)
    return {"provider": provider, "url": url, "state": state}
