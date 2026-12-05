"""The PayPal key test: the token step, then one read for each part of PayPal the pay links use.

The client id and secret draw a token inside the keyed call; a refused pair
refuses the whole read. A list of one invoice proves Invoicing, a one-day
transaction search proves Reporting, each read as the core reads a key
test's answer (403 missing). Only each answer's status is read; no provider
text reaches the answer.
"""
from __future__ import annotations

from erpclaw_core import connector_keys, outside
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.connector_call import refusal_for

from . import paypal_links as links

TITLE = "PayPal"
KEY_NAMES = ("paypal_client_id", "paypal_client_secret")

_NO_ANSWER = ("outside_unavailable", "outside_no_answer")


def _status(ctx: Ctx, path: str, params: dict) -> int | str:
    """The answer's status, or "unreachable" with no answer. A refused key (the token step's 401 among them)
    or a rate limit refuses the whole read."""
    try:
        ans = links.call(ctx, "GET", path, params=params)
    except Refusal as exc:
        if exc.code not in _NO_ANSWER:
            raise
        return "unreachable"
    found = refusal_for(ans)
    if found is not None and found.code in ("key_refused", "rate_limited"):
        raise found
    return ans.status


def check_key(ctx: Ctx) -> list[dict]:
    """The token step, Invoicing and Reporting, in that order."""
    day = ctx.today.isoformat()
    with outside.for_books(ctx.conn):
        invoicing = _status(ctx, links.INVOICES_PATH, {"page_size": "1"})
        reporting = _status(ctx, "/v1/reporting/transactions", {
            "start_date": f"{day}T00:00:00Z", "end_date": f"{day}T23:59:59Z",
            "fields": "transaction_info", "page_size": "1"})
    token = "unknown" if invoicing == reporting == "unreachable" else "ok"
    return [
        {"permission": "oauth", "resource": "Access token", "level": "Read", "result": token},
        {"permission": "invoicing", "resource": "Invoicing", "level": "Write",
         "result": connector_keys.key_test_check_result(invoicing)},
        {"permission": "reporting", "resource": "Transaction search", "level": "Read",
         "result": connector_keys.key_test_check_result(reporting)},
    ]
