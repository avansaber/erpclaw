"""Bank statement lines from a feed, as two services other plugins call.

A feed passes its lines here: the bank account they belong to, the
connection's label, the import card's operation key, and the lines. The
preview names the statement they would land on and marks the lines that
may already be in the books; the write takes them onto that statement.

The body is not in ERPClaw yet: both services refuse, so a caller wired
to this seam fails loudly instead of staging lines nowhere.
"""
from __future__ import annotations

import datetime as dt

from pydantic import Field

from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Money, Service, ServiceModel
from erpclaw_core.previews import CardRow

TEXT = "Bank lines from a feed are not in ERPClaw yet."
CODE = "feed_lines_unsupported"


class FedLine(ServiceModel):
    """One statement line as the feed passed it: money in is above zero."""

    line_id: str = Field(min_length=1, max_length=200)
    date: dt.date
    amount: Money
    description: str = Field(max_length=500)
    reference: str | None = Field(default=None, max_length=140)


class FeedLinesIn(ServiceModel):
    account_id: str = Field(min_length=1, max_length=36)
    source: str = Field(min_length=1, max_length=200)
    card_key: str = Field(min_length=1, max_length=200)
    lines: list[FedLine] = Field(min_length=1, max_length=1000)


class FedPreviewLine(ServiceModel):
    line_id: str
    repeat_of: str | None = None


class PreviewFedLinesOut(ServiceModel):
    statement: str
    new_statement: bool
    lines: list[FedPreviewLine] = []
    read_set: list[tuple[str, str]] = []
    card_rows: list[CardRow] = []


class TakeFedLinesOut(ServiceModel):
    statement: str
    added: int = Field(ge=0)
    skipped: int = Field(ge=0)


def preview_fed_lines(ctx: Ctx, inp: FeedLinesIn) -> dict:
    """Where fed lines would land and which may repeat the books; refused."""
    raise Refusal(TEXT, CODE)


def take_fed_lines(ctx: Ctx, inp: FeedLinesIn) -> dict:
    """Take fed lines onto their statement; refused."""
    raise Refusal(TEXT, CODE)


SERVICES = [
    Service("preview_fed_lines", "read", FeedLinesIn, PreviewFedLinesOut, preview_fed_lines),
    Service("take_fed_lines", "write", FeedLinesIn, TakeFedLinesOut, take_fed_lines),
]
