"""The row helpers every plugin's export files share: money's exact spelling, and whether a document stood.

A plugin never imports another plugin's package, so the builders that moved into the plugins that own the data
read these from core.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx
from erpclaw_core.money import quantize


def _money(value: Decimal, currency: str) -> str:
    """A computed amount's exact spelling, as the books store money."""
    return format(quantize(value, currency), "f")


def _reversal_dates(ctx: Ctx, voucher_type: str) -> dict[str, date]:
    """Each voucher's reversal business date, by voucher id: a document keeps no
    cancellation date itself, but core's ledger dates every reversal."""
    post = m.posting
    rows = ctx.conn.execute(select(post.c.voucher_id, post.c.posting_date).where(
        post.c.company_id == ctx.company_id, post.c.voucher_type == voucher_type + ":reversal")).all()
    return {voucher_id: day for voucher_id, day in rows}


def _stood_at(reversals: dict[str, date], voucher_id: str, hi: date) -> bool:
    """A document reversed after hi still stood at hi."""
    return voucher_id not in reversals or reversals[voucher_id] > hi


money = _money
reversal_dates = _reversal_dates
stood_at = _stood_at
