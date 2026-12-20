"""Test the SimpleFIN access address with a balances-only read.

`test_bank_feed_key` makes one accounts call that asks for balances only and
reports whether the address works. It is a request to the Bridge like any
fetch, so it spends one of the connection's day fetches; the door runs this
read read-only, so the spend happens in a transaction of its own.
"""
from __future__ import annotations

from pydantic import Field

from erpclaw_core import dialect
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.connector_keys import key_test_answer
from erpclaw_core.contracts import Contract, Input, Result
from erpclaw_core.declarations import ToolPlace

from .simplefin import KEY_NAME, KEY_REFUSED_TEXT, PLUGIN, accounts, spend_budget

NAME = "test_bank_feed_key"

DESCRIPTION = ("Test the SimpleFIN access address with a balances-only read. "
               "It spends one of the day's 4 fetches.")

RESOURCE = "SimpleFIN accounts"


class TestBankFeedKey(Input):
    connection: str | None = Field(
        default=None, min_length=1, max_length=60,
        description="The feed connection's label. Empty tests the books' connection.")


# The answer error for each refusal of the one accounts call. The call is the
# key's first and only call, so a refused key is the answer's error and the one
# check reads unknown, as for no answer at all.
_ERRORS = {"key_refused": "key_refused", "outside_unavailable": "unreachable",
           "provider_refused": "unknown", "provider_answer_bad": "unknown"}

WORKS_TEXT = "The SimpleFIN access address works: accounts can be read."
UNREACHED_TEXT = ("SimpleFIN could not be reached, so the access address could not "
                  "be tested.")


def _answer(error: str | None) -> dict:
    """The key test answer for the accounts check, built by the one shared shape."""
    check = {"permission": "accounts", "resource": RESOURCE, "level": "read",
             "result": "ok" if error is None else "unknown"}
    return key_test_answer(PLUGIN, KEY_NAME, error=error, checks=[check])


def run_test_key(ctx: Ctx, inp: TestBankFeedKey) -> Result:
    """Spend one day fetch and report whether the access address works."""
    with dialect.independent_transaction(ctx.conn) as conn:
        spent = spend_budget(conn, ctx.company_id, inp.connection, ctx.today)
    try:
        accounts(ctx, spent, 0, balances_only=True)
    except Refusal as error:
        if error.code not in _ERRORS:
            raise
        text = KEY_REFUSED_TEXT if error.code == "key_refused" else UNREACHED_TEXT
        return Result(text, _answer(_ERRORS[error.code]), [], [])
    return Result(WORKS_TEXT, _answer(None), [], [])


TEST_BANK_FEED_KEY_CONTRACT = Contract(
    NAME, "bank_feeds", "read", DESCRIPTION, TestBankFeedKey, run=run_test_key)

CONTRACTS = [TEST_BANK_FEED_KEY_CONTRACT]
SERVICES = []

DECLARES = {
    "tool_areas": {NAME: ToolPlace(area="bank_feeds", place=720)},
}
