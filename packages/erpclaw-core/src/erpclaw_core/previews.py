"""Shared shapes for services that preview a document and then make it.

A preview shows what its write would post and binds the rows it read; the
write posts the same lines. Every such service returns its posting lines in
one shape (the account's number and name, the debit and credit as exact
decimal text, the party's name when the line carries one) and the rows it
read as pairs of table and key. A preview also returns the rows its card
would show, each a label and a value, so a caller can show them without
writing words of its own.

The bank-or-clearing check lives here too: one place that refuses an
account that is not a usable bank or clearing leaf, with the codes the
books already use for that.
"""
from __future__ import annotations

from .common import Refusal
from .contracts import ServiceModel

BANK_OR_CLEARING = ("bank", "provider_clearing")


class PostingLine(ServiceModel):
    """One posting line as a service returns it: the account's number and
    name, the debit and credit as exact decimal text, and the party's name
    when the line carries a party, else empty."""

    account_number: str
    account_name: str
    debit: str
    credit: str
    party: str = ""


class CardRow(ServiceModel):
    """One row of a preview's card: the label the card shows and its value."""

    label: str
    value: str


class PreviewBase(ServiceModel):
    """What every preview of a make-service returns beside its own fields:
    the posting lines, the rows the caller's card must bind, and the card's
    rows."""

    lines: list[PostingLine] = []
    read_set: list[tuple[str, str]] = []
    card_rows: list[CardRow] = []


def require_bank_or_clearing(account: dict) -> None:
    """A bank or clearing leaf that is not frozen, or the refusal naming it.

    A group account or one of another kind is not a bank or clearing
    account; a frozen one is refused as frozen.
    """
    if account["is_group"] or account["account_type"] not in BANK_OR_CLEARING:
        raise Refusal(f"{account['number']} {account['name']} is not a bank or clearing account.",
                      "account_not_bank")
    if account["frozen"]:
        raise Refusal(f"{account['number']} {account['name']} is frozen.", "account_frozen")
