"""Codes from gapless counters without a fiscal year.

Each company holds one counter for each series in ``number_series`` with
fiscal year zero. The counter skips codes a record already holds, so a code
typed by hand is never given twice. A preview peeks without writing.
"""
from __future__ import annotations

from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from . import models as m
from .common import Ctx, Refusal
from .ledger import _for_update

# The record-code series the core hands out: ITEM for items, SUP for suppliers.
SERIES = ("ITEM", "SUP")


def _code(series: str, value: int) -> str:
    return f"{series}-{value:04d}"


def ensure_unique_code(code: str, taken: Callable[[str], bool], message: str) -> None:
    """Refuse with code_exists when a record already holds ``code``.

    The caller compares without case over its own records through ``taken`` (the same shape ``peek_code``
    and ``next_code`` take, so one check serves the uniqueness refusal and the counter) and names its own
    record kind in ``message``.
    """
    if taken(code):
        raise Refusal(message, "code_exists")


def peek_code(ctx: Ctx, series: str, taken: Callable[[str], bool]) -> str:
    """The next free code of the series, without taking it.

    Reads the counter row when it exists, else starts at one, then skips
    every code ``taken`` reports. Writes nothing.
    """
    row = ctx.conn.execute(select(m.number_series.c.next_value).where(
        m.number_series.c.company_id == ctx.company_id,
        m.number_series.c.series == series,
        m.number_series.c.fiscal_year == 0)).scalar_one_or_none()
    value = row if row is not None else 1
    while taken(_code(series, value)):
        value += 1
    return _code(series, value)


def next_code(ctx: Ctx, series: str, taken: Callable[[str], bool]) -> str:
    """Take and return the next free code of the series.

    The series row is made when absent, locked for the transaction, then
    advanced past the taken code and every skipped one, so two callers never
    take the same code and a rolled-back take gives its value back.
    """
    ns = m.number_series
    key = (ns.c.company_id == ctx.company_id) & (ns.c.series == series) & (ns.c.fiscal_year == 0)
    first = dict(company_id=ctx.company_id, series=series, fiscal_year=0, next_value=1)
    ctx.conn.execute(pg_insert(ns).values(**first).on_conflict_do_nothing())
    value = ctx.conn.execute(_for_update(ctx, select(ns.c.next_value).where(key))).scalar_one()
    while taken(_code(series, value)):
        value += 1
    ctx.conn.execute(ns.update().where(key).values(next_value=value + 1))
    return _code(series, value)
