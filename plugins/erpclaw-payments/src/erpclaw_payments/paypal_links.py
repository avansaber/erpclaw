"""PayPal pay links: a PayPal invoice with the ERPClaw invoice number, sent for its payer link.

PayPal's plain payment links cannot take one payment only, so a pay link here
is a PayPal invoice. The create makes it as a draft; the send, with no mail
from PayPal (the person's own mail carries the link), makes it payable and
gives its payer link. A cancel switches it off. Ids and links come from
PayPal's answers only; no provider text reaches a refusal. Every call draws a
token with the client id and secret inside the keyed call, so neither ever
reaches this module, a log or the books.
"""
from __future__ import annotations

import re
from urllib.parse import quote

from sqlalchemy import select

from erpclaw_core import outside
from erpclaw_core.common import Refusal
from erpclaw_core.connector_call import Answer, refusal_for
from erpclaw_core.masters import customers
from erpclaw_core.money import canonical, to_decimal

from . import providers

CARD_WORDS = "PayPal gets the customer's name and email, in your own PayPal account."

KEY = "paypal_client_id"
TOKEN_PATH = "/v1/oauth2/token"
INVOICES_PATH = "/v2/invoicing/invoices"
# send_to_recipient false: PayPal mails no one; the person's own mail carries the payer link.
QUIET = {"send_to_recipient": False, "send_to_invoicer": False}

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,126}")
_NOT_IN_TAG = re.compile(r"[^A-Za-z0-9._-]")


def call(ctx, method: str, path: str, *, params=None, json_body=None, request_id: str | None = None,
         tag: str | None = None):
    """One keyed call to PayPal for these books: the sandbox host when the setting says so, else the live one."""
    from erpclaw_core import connector_call

    url = f"https://{providers.host(ctx, 'paypal')}{path}"
    idempotency = ("PayPal-Request-Id", request_id) if request_id else None
    with outside.for_books(ctx.conn):
        return connector_call.call("payments", KEY, method, url, auth="token", token_path=TOKEN_PATH,
                                   params=params, json_body=json_body, idempotency=idempotency,
                                   replay_tag=tag)


def tag(text: str) -> str:
    """A recorded reply's tag from the books' own text: letters, digits, dot, dash and underscore."""
    return _NOT_IN_TAG.sub("-", str(text)).lstrip(".") or "-"


def refused(ans: Answer) -> Refusal | None:
    """The core refusal for PayPal's answer, or None for a 2xx. PayPal refuses a key with a 401 or a 403,
    so both read as the refused key."""
    if ans.status == 403:
        ans = Answer(401, ans.data, ans.host, ans.fetched_at)
    return refusal_for(ans)


def invoice_path(invoice_id: str, action: str = "") -> str:
    """The path of one PayPal invoice, or of one of its actions (send, cancel)."""
    return f"{INVOICES_PATH}/{quote(invoice_id, safe='')}" + (f"/{action}" if action else "")


def good_id(value) -> bool:
    """Whether a value reads as a PayPal invoice id."""
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def _links_of(data: dict) -> list[dict]:
    """The answer itself (a send answers with one link) and each entry of its `links`."""
    found = [data]
    links = data.get("links")
    if isinstance(links, list):
        found.extend(entry for entry in links if isinstance(entry, dict))
    return found


def _invoice_id(data) -> str | None:
    """The invoice's id from an answer: its `id`, or the last part of its `self` link."""
    if not isinstance(data, dict):
        return None
    if good_id(data.get("id")):
        return data["id"]
    for link in _links_of(data):
        href = link.get("href")
        if link.get("rel") == "self" and isinstance(href, str):
            last = href.split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1]
            if good_id(last):
                return last
    return None


def payer_view(data) -> str | None:
    """The payer link of a send answer: its `payer-view` link, as PayPal gave it."""
    if not isinstance(data, dict):
        return None
    for link in _links_of(data):
        href = link.get("href")
        if link.get("rel") == "payer-view" and isinstance(href, str) and href.startswith("https://") \
                and len(href) <= 2048:
            return href
    return None


def _customer(ctx, customer_id: str) -> tuple[str | None, str | None]:
    """The customer's name and email, from the books' customer record."""
    found = next((c for c in customers(ctx) if c["id"] == customer_id), None)
    if found is None:
        return None, None
    return found["name"], found["email"]


def invoice_body(ctx, row: dict) -> dict:
    """The PayPal invoice for a pay link row: its number, currency, customer and one line at the link's amount."""
    number = str(row["invoice_number"])
    currency = str(row["currency"])
    value = canonical(to_decimal(row["amount"]), currency)
    name, email = _customer(ctx, row["customer_id"])
    billing: dict = {}
    if name:
        billing["business_name"] = name
    if email:
        billing["email_address"] = email
    body: dict = {"detail": {"invoice_number": number, "currency_code": currency}}
    if billing:
        body["primary_recipients"] = [{"billing_info": billing}]
    body["items"] = [{"name": f"Invoice {number}", "quantity": "1",
                      "unit_amount": {"currency_code": currency, "value": value}}]
    return body


def send(ctx, invoice_id: str, key: str) -> tuple[bool, str | None]:
    """Send one PayPal invoice with no mail: (answered, its payer link or None).

    No answer gives (False, None). A refused key or a rate limit refuses; another
    refusal gives (True, None), and the next check reads the invoice again.
    """
    try:
        ans = call(ctx, "POST", invoice_path(invoice_id, "send"), json_body=dict(QUIET),
                   request_id=f"{key}-send")
    except Refusal as exc:
        if exc.code == "outside_no_answer":
            return False, None
        raise
    found = refused(ans)
    if found is None:
        return True, payer_view(ans.data)
    if found.code in ("key_refused", "rate_limited"):
        raise found
    return True, None


def create(ctx, row: dict) -> dict:
    """Make the PayPal invoice for a pay link row, then send it for its payer link.

    Returns ``{"provider_link_id", "url", "made"}``: ``made`` with the payer link
    when both calls answered. The send without an answer, or an answer without
    a payer link, keeps the invoice's id with no URL; the next check reads the
    invoice and sends it when it is still a draft. A send refused for another
    reason keeps the id the same way, since the invoice exists at PayPal. The
    create without an answer raises ``outside_no_answer`` from the call; a
    refused create refuses as the core reads its answer: the key, the rate
    limit, or the request.
    """
    number = str(row["invoice_number"])
    key = str(row["idempotency_key"])
    ans = call(ctx, "POST", INVOICES_PATH, json_body=invoice_body(ctx, row), request_id=key, tag=tag(number))
    found = refused(ans)
    if found is not None:
        raise found
    invoice_id = _invoice_id(ans.data)
    if invoice_id is None:
        return {"provider_link_id": None, "url": None, "made": False}
    try:
        _, url = send(ctx, invoice_id, key)
    except Refusal:
        return {"provider_link_id": invoice_id, "url": None, "made": False}
    if url is None:
        return {"provider_link_id": invoice_id, "url": None, "made": False}
    return {"provider_link_id": invoice_id, "url": url, "made": True}


def row_key(ctx, invoice_id: str) -> str:
    """The idempotency base of a PayPal invoice: its pay link row's key, else its id."""
    from . import tables as t

    found = ctx.conn.execute(select(t.link.c.idempotency_key).where(
        t.link.c.company_id == ctx.company_id, t.link.c.provider == "paypal",
        t.link.c.provider_link_id == invoice_id)).first()
    return str(found[0]) if found is not None and found[0] else invoice_id


def switch_off(ctx, invoice_id: str) -> bool:
    """Cancel one sent PayPal invoice. True when confirmed (2xx or 404), else False.

    Never raises for a provider answer. A draft cannot be paid, and PayPal
    refuses to cancel it: that leaves the switch-off unconfirmed, and the next
    read confirms it from the invoice's status with no further call. PayPal
    answers a cancel with an empty body, which the keyed call reads as no
    answer; the next read confirms that one the same way.
    """
    if not good_id(invoice_id):
        return False
    try:
        ans = call(ctx, "POST", invoice_path(invoice_id, "cancel"), json_body=dict(QUIET),
                   request_id=f"{row_key(ctx, invoice_id)}-off")
    except Refusal:
        return False
    return providers.switch_off_confirmed(ans.status)
