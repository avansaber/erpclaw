"""Stripe pay links: make one, switch one off, close one, and list them.

One POST makes a link with its price inline; one POST switches a link off,
for a card that changes its invoice or for the link's own close card; one
GET a page lists them. The link's id and URL come from Stripe's answer
only, and no text of Stripe's reaches a refusal.
"""
from __future__ import annotations

from urllib.parse import quote

from sqlalchemy import select

from erpclaw_core import connector_call, outside
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.connector_call import Answer, refusal_for

from . import providers
from . import tables as t
from .findings import answer_bad, stripe_pages
from .stripe_currencies import minor_from_amount

_PLUGIN = "payments"
_KEY = "stripe_restricted_key"
_LINKS_PATH = "/v1/payment_links"
_LINKS_URL = f"https://api.stripe.com{_LINKS_PATH}"


def _post(ctx: Ctx, url: str, form: list, idempotency_key: str) -> Answer:
    """One POST to Stripe inside the books' outside marker, so marked books read a recorded reply."""
    with outside.for_books(ctx.conn):
        return connector_call.call(_PLUGIN, _KEY, "POST", url, auth="bearer", form=form,
                                   idempotency=("Idempotency-Key", idempotency_key))


def _refused(ans: Answer) -> Refusal | None:
    """The refusal for Stripe's answer, or None for a 2xx: a 401 or 403 refuses the key, a 429 the rate, another
    4xx the link."""
    if ans.status == 403:
        ans = Answer(401, ans.data, ans.host, ans.fetched_at)
    refused = refusal_for(ans)
    if refused is not None and refused.code == "provider_refused":
        return Refusal("Stripe refused the pay link; nothing was saved.", "provider_refused")
    return refused


def check_amount(amount, currency: str) -> None:
    """Refuse an amount Stripe cannot take, by Stripe's own rules: the pay link card says so before anything is
    sent."""
    minor_from_amount(amount, currency)


def create(ctx: Ctx, row: dict) -> dict:
    """Make the Stripe link of one pay link row: ``{"provider_link_id", "url", "made"}``.

    The row's idempotency key goes in the header, so a second send of the same
    row gets the same link back. No answer refuses ``outside_no_answer`` from
    the call itself.
    """
    number, currency, key = row["invoice_number"], row["currency"], row["idempotency_key"]
    form = [
        ("line_items[0][price_data][currency]", currency.lower()),
        ("line_items[0][price_data][product_data][name]", f"Invoice {number}"),
        ("line_items[0][price_data][unit_amount]", str(minor_from_amount(row["amount"], currency))),
        ("line_items[0][quantity]", "1"),
        ("restrictions[completed_sessions][limit]", "1"),
        ("payment_method_types[0]", "card"),
        ("metadata[erpclaw_invoice]", number),
        ("metadata[erpclaw_key]", key),
        ("payment_intent_data[metadata][erpclaw_invoice]", number),
    ]
    ans = _post(ctx, _LINKS_URL, form, key)
    refused = _refused(ans)
    if refused is not None:
        raise refused
    data = ans.data if isinstance(ans.data, dict) else {}
    link_id, url = data.get("id"), data.get("url")
    if not isinstance(link_id, str) or not link_id:
        raise answer_bad()
    if isinstance(url, str) and url.startswith("https://"):
        return {"provider_link_id": link_id, "url": url, "made": True}
    return {"provider_link_id": link_id, "url": "", "made": False}


def switch_off(ctx: Ctx, provider_link_id: str) -> bool:
    """Switch one Stripe link off: True when Stripe confirms it (a 2xx, or a 404), False for any other answer or
    none. Never refuses."""
    key = ctx.conn.execute(select(t.link.c.idempotency_key).where(
        t.link.c.company_id == ctx.company_id, t.link.c.provider == "stripe",
        t.link.c.provider_link_id == provider_link_id)).scalar_one_or_none()
    try:
        ans = _post(ctx, f"{_LINKS_URL}/{quote(provider_link_id, safe='')}", [("active", "false")],
                    f"{key or provider_link_id}-off")
    except Refusal:
        return False
    return providers.switch_off_confirmed(ans.status)


# Why Stripe did not switch a link off, by the refusal of its answer, in the owner's words.
_NOT_CLOSED = {
    "key_refused": "Stripe refused the books' key; check it in the ERPClaw app's settings",
    "rate_limited": "Stripe is limiting calls right now; try again later",
    "outside_no_answer": "Stripe did not answer; try again later",
    "outside_unavailable": "Stripe could not be reached; try again later",
    "no_key": "no Stripe key is set; add it in the ERPClaw app's settings",
}


def _not_closed(number: str, code: str) -> Refusal:
    why = _NOT_CLOSED.get(code, "Stripe refused to switch it off")
    return Refusal(f"The Stripe pay link for {number} is not closed: {why}. Nothing was changed in the books.", code)


def close(ctx: Ctx, row: dict) -> None:
    """Switch one Stripe link off for its close card (``active=false``, as the switch-off does). Returns when
    Stripe confirms it (a 2xx, or a 404: Stripe has no such link); refuses with words for any other answer or none,
    so the card changes nothing in the books. No text of Stripe's reaches the refusal."""
    number, link_id = row["invoice_number"], row["provider_link_id"]
    try:
        ans = _post(ctx, f"{_LINKS_URL}/{quote(link_id, safe='')}", [("active", "false")],
                    f"{row['idempotency_key']}-close")
    except Refusal as exc:
        raise _not_closed(number, exc.code) from None
    if providers.switch_off_confirmed(ans.status):
        return
    refused = refusal_for(Answer(401, ans.data, ans.host, ans.fetched_at) if ans.status == 403 else ans)
    raise _not_closed(number, refused.code if refused is not None else "outside_no_answer")


def find_links(ctx: Ctx) -> list[dict]:
    """Every Stripe link, one GET a page, as one link update each: ``{"provider_link_id", "active", "url",
    "invoice", "key", "paid"}``; ``paid`` is always false here."""
    updates = []
    for link in stripe_pages(_LINKS_PATH, {"limit": "100"}, None):
        link_id, url = link.get("id"), link.get("url")
        if not isinstance(link_id, str) or not link_id:
            raise answer_bad()
        meta = link.get("metadata") if isinstance(link.get("metadata"), dict) else {}
        updates.append({"provider_link_id": link_id, "active": link.get("active") is True,
                        "url": url if isinstance(url, str) and url.startswith("https://") else "",
                        "invoice": meta.get("erpclaw_invoice"), "key": meta.get("erpclaw_key"), "paid": False})
    return updates
