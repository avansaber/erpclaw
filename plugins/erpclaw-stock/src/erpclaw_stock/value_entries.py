"""The value-only stock entry's models: one receipt entry gains value with no quantity.

A freight charge over receipts calls these by import inside the stock plugin;
no other plugin reaches them, so there is no contract and no declared service.
"""
from __future__ import annotations

from datetime import date

from pydantic import Field

from erpclaw_core.contracts import ServiceModel
from erpclaw_core.previews import PreviewBase


class AddValueLine(ServiceModel):
    """One value line: the receipt entry and the value above zero it gains."""

    entry: str
    value: str


class AddValueInput(ServiceModel):
    """The write's input: whose voucher, when, and the lines it revalues."""

    voucher_type: str
    voucher: str
    posting_date: date
    lines: list[AddValueLine] = Field(min_length=1)


class ValueLedgerLine(ServiceModel):
    """One inventory line the write returns for its voucher's posting."""

    account: str
    debit: str
    credit: str
    currency: str


class PreviewAddValueOut(PreviewBase):
    """What the value preview would post, and the rows its card binds."""

    total: str
    currency: str
    ledger_lines: list[ValueLedgerLine]


class AddValueOut(ServiceModel):
    """What the value write posted: the total, the inventory lines, the rows."""

    total: str
    currency: str
    ledger_lines: list[ValueLedgerLine]
    entry_ids: list[str]
