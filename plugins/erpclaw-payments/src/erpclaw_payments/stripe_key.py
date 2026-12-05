"""The Stripe key test: one call for each permission the restricted key needs.

A list read proves a read permission; a create with no body proves a write
permission (Stripe answers 400 when the right is there and the body is not).
Only each answer's status is read; no provider text reaches the answer.
"""
from __future__ import annotations

from erpclaw_core import connector_call, connector_keys, outside
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.connector_call import refusal_for

TITLE = "Stripe"
KEY_NAMES = ("stripe_restricted_key",)
_HOST = "https://api.stripe.com"

# permission, resource, level, method, path: the restricted key's eight permissions, in order.
CHECKS = (
    ("payment_links_write", "Payment Links", "Write", "POST", "/v1/payment_links"),
    ("checkout_session_read", "Checkout Sessions", "Read", "GET", "/v1/checkout/sessions"),
    ("charge_read", "Charges", "Read", "GET", "/v1/refunds"),
    ("dispute_read", "Disputes", "Read", "GET", "/v1/disputes"),
    ("balance_read", "Balance", "Read", "GET", "/v1/balance"),
    ("payout_read", "Payouts", "Read", "GET", "/v1/payouts"),
    ("product_write", "Products", "Write", "POST", "/v1/products"),
    ("plan_write", "Prices", "Write", "POST", "/v1/prices"),
)

_NO_ANSWER = ("outside_unavailable", "outside_no_answer")


def _check_one(permission: str, resource: str, level: str, method: str, path: str) -> dict:
    """One permission's check. A refused key or a rate limit refuses the whole read."""
    params = {"limit": "1"} if method == "GET" and path != "/v1/balance" else None
    try:
        answer = connector_call.call("payments", KEY_NAMES[0], method, _HOST + path,
                                     auth="bearer", params=params)
    except Refusal as exc:
        if exc.code not in _NO_ANSWER:
            raise
        return {"permission": permission, "resource": resource, "level": level, "result": "unknown"}
    refused = refusal_for(answer)
    if refused is not None and refused.code == "key_refused":
        raise Refusal("Stripe refused this key.", "key_refused")
    if refused is not None and refused.code == "rate_limited":
        raise Refusal("Stripe rate limited the key test; try again in a moment.", "rate_limited")
    return {"permission": permission, "resource": resource, "level": level,
            "result": connector_keys.key_test_check_result(answer.status)}


def check_key(ctx: Ctx) -> list[dict]:
    """Each permission's check, in order."""
    with outside.for_books(ctx.conn):
        return [_check_one(*check) for check in CHECKS]
