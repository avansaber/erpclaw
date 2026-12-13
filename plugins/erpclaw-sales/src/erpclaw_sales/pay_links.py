"""Pay links on sales cards: every card that changes an invoice switches its pay link off.

The link itself lives with the payments plugin. Each affected card keeps the
same shape: `note` in its preview, `switch_off` in its commit. The preview
shows the payments plugin's own words on a "Pay link" line and returns them,
so the card's token takes them: a link that comes or goes between the card
and its approval makes the card stale. The commit switches each link off and
never fails the card for it.

With the payments plugin off or not installed, both calls do nothing.
"""
from __future__ import annotations

from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Shown
from erpclaw_core.payment_link import link_for
from erpclaw_core.plugins import call_service

PREVIEW_SWITCH_OFF = "payments.preview_switch_off_link"
SWITCH_OFF = "payments.switch_off_link"
NOTE = "payments.pay_link_note"

PROVIDER_TITLES = {"stripe": "Stripe", "paypal": "PayPal"}


def provider_title(provider: str) -> str:
    """The provider's name as cards and mails show it."""
    return PROVIDER_TITLES.get(provider, provider)


def note(ctx: Ctx, sh: Shown, numbers: list[str], reason: str) -> list[str]:
    """Each invoice's "Pay link" card line, for a card that switches links off.

    For a live link the payments plugin's own words go on the card; the
    returned words go into the card's token. With no live link nothing is
    shown and nothing is returned, so the card stays exactly today's.
    """
    words: list[str] = []
    for number in numbers:
        try:
            out = call_service(ctx, "sales", PREVIEW_SWITCH_OFF,
                               {"invoice": number, "reason": reason})
        except Refusal as refusal:
            if refusal.code != "plugin_not_enabled":
                raise
            continue
        if out.get("words"):
            sh.line("Pay link", out["words"])
            words.append(out["words"])
    return words


def switch_off(ctx: Ctx, numbers: list[str], reason: str) -> None:
    """Switch each invoice's pay link off, inside the card's commit.

    Never fails the card: the payments service never refuses for a
    provider's answer, and with the payments plugin off there is nothing
    to switch off.
    """
    for number in numbers:
        try:
            call_service(ctx, "sales", SWITCH_OFF, {"invoice": number, "reason": reason})
        except Refusal as refusal:
            if refusal.code != "plugin_not_enabled":
                raise


def invoice_link(ctx: Ctx, invoice_id: str) -> dict | None:
    """The invoice's confirmed pay link through the core slot, None when the
    invoice has none or the payments plugin fills nothing."""
    return link_for(ctx, invoice_id)


def link_note(ctx: Ctx, number: str) -> str:
    """The payments plugin's words for the invoice's paid pay link whose
    posting the owner undid, for the owner's card; empty with no such link or
    with the payments plugin off."""
    try:
        out = call_service(ctx, "sales", NOTE, {"invoice": number})
    except Refusal as refusal:
        if refusal.code != "plugin_not_enabled":
            raise
        return ""
    return out.get("words") or ""
