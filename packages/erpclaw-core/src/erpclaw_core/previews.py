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
from .contracts import Shown, ServiceModel
from .money import quantize, to_decimal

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


class TaxWord(ServiceModel):
    """One sentence about the tax of a line, as a make-service gives it to its caller: a code, the text, and the
    figures that the text shows, in their order, as exact decimal text."""

    code: str
    text: str
    figures: list[str] = []


def record_figures(sh: Shown, figures: list[str]) -> None:
    """Record the figures of a word as a card string takes them: a figure with more places than the money has is a
    price."""
    for figure in figures:
        value = to_decimal(figure)
        if value == quantize(value, sh.currency):
            sh.amount(value)
        else:
            sh.unit_price(value)


def show_tax_words(sh: Shown, ask: list[dict], tell: list[dict]) -> None:
    """The words of a make-service on its caller's card: what asks as a warning, what is told as a row "Tax note".
    Each figure of a word is recorded with it. The label "Tax" is not used: a row of that label is a tax of the
    document."""
    for word in ask:
        record_figures(sh, word["figures"])
        sh.warning(word["text"])
    for word in tell:
        record_figures(sh, word["figures"])
        sh.line("Tax note", word["text"])


def answer_tax_words(sh: Shown, tell: list[dict], number: str) -> tuple[str, list[str]]:
    """The sentences of an answer from the words that are told, and their figures as the answer lists them (each
    figure named "tax_note" in the amounts of the result)."""
    shown = []
    for word in tell:
        for figure in word["figures"]:
            value = to_decimal(figure)
            if value == quantize(value, sh.currency):
                shown.append(sh.amount(value, "tax_note", number))
            else:
                shown.append(sh.unit_price(value, "tax_note", number))
    return " ".join(word["text"] for word in tell), shown
