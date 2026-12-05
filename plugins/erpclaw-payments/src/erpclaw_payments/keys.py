"""Test an online payments key against its provider.

Each provider's `<provider>_key` module holds its key names and its checks;
this read finds the module for the key's name and answers its checks.
"""
from __future__ import annotations

from pydantic import Field

from erpclaw_core import connector_keys
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Contract, Input, Result
from erpclaw_core.declarations import ToolPlace

from . import paypal_key, stripe_key

DEFAULT_KEY = "stripe_restricted_key"


class TestPaymentKeys(Input):
    key_name: str | None = Field(
        default=None, max_length=60,
        description="The key to test, one of the payments key names. Leave empty for the Stripe key.")


_CHECKERS = {name: stripe_key for name in stripe_key.KEY_NAMES}
_CHECKERS.update({name: paypal_key for name in paypal_key.KEY_NAMES})


def _checker(key_name: str):
    """The provider's key module for this key name, or the refusal when no module tests it."""
    module = _CHECKERS.get(key_name)
    if module is None:
        raise Refusal(f"There is no key test for {key_name}.", "key_test_unavailable")
    return module


def run_test_payment_keys(ctx: Ctx, inp: TestPaymentKeys) -> Result:
    name = inp.key_name.strip() if inp.key_name and inp.key_name.strip() else DEFAULT_KEY
    checker = _checker(name)
    checks = checker.check_key(ctx)
    title = getattr(checker, "TITLE", name)
    ok = sum(1 for c in checks if c["result"] == "ok")
    missing = sum(1 for c in checks if c["result"] == "missing")
    unknown = len(checks) - ok - missing
    text = f"{title} key: {len(checks)} checks, {ok} ok, {missing} missing, {unknown} unknown."
    answer = connector_keys.key_test_answer("payments", name, error=None, checks=checks)
    data = {"connectorId": answer["connectorId"], "keyName": answer["keyName"],
            "checks": answer["checks"]}
    return Result(text, data)


TEST_PAYMENT_KEYS = Contract(
    "test_payment_keys", "payments", "read",
    "Test an online payments key against its provider: each permission it needs, with ok, missing or unknown. "
    "Reads only; answers at once.",
    TestPaymentKeys, run=run_test_payment_keys, amounts=())

CONTRACTS = [TEST_PAYMENT_KEYS]
DECLARES = {"tool_areas": {"test_payment_keys": ToolPlace(area="payments", place=70)}}
