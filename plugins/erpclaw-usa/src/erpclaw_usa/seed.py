"""US chart and state-rate seeds for fresh US books.

The replace deletes account rows and never runs as the runtime role; the
insert and the rate seeds only insert, so the approved set-up commit calls
them. All run on the caller's transaction and commit nothing. Fresh books
only: all refuse once postings exist.
"""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from sqlalchemy import select

from erpclaw_core import accounts
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, new_id
from erpclaw_core.db import metadata

OWNER_ONLY = True  # the runtime-policy scanner skips this module: the replace deletes account rows

DATA = Path(__file__).parent / "data"
ACCOUNT_PREFIX = "Tax payable \u2014 "  # matches the tax plugin's rate accounts
ACCOUNT_LOW, ACCOUNT_HIGH = 2210, 2299


def _tax_rate_table():
    """The tax plugin's rate table from core's registry (never an import of its package)."""
    return metadata.tables["tax_rate"]


def _chart_rows() -> list[dict]:
    """The US leaf rows from ``data/usa_chart.json``."""
    return json.loads((DATA / "usa_chart.json").read_text(encoding="utf-8"))


def _rates_rows() -> list[dict]:
    """The US rate rows from ``data/usa_rates.json``."""
    return json.loads((DATA / "usa_rates.json").read_text(encoding="utf-8"))


def _has_postings(ctx: Ctx) -> bool:
    return ctx.conn.execute(select(m.posting.c.id).where(
        m.posting.c.company_id == ctx.company_id).limit(1)).first() is not None


def insert_usa_chart(ctx: Ctx) -> dict:
    """Insert the US chart's leaves into groups-only books.

    The set-up path: pending books hold the 6 groups and no leaves, so the US
    leaves are inserted with fixed numbers and nothing is deleted. Refused
    when any posting exists or any leaf exists, changing nothing. Returns the
    inserted leaf count.
    """
    if _has_postings(ctx):
        raise Refusal("The chart cannot be replaced once postings exist.", "postings_exist")
    if ctx.conn.execute(select(m.account.c.id).where(
            m.account.c.company_id == ctx.company_id, m.account.c.is_group.is_(False)).limit(1)).first() is not None:
        raise Refusal("The US chart can only be inserted into books that hold the groups alone.", "leaves_exist")
    rows = _chart_rows()
    for row in rows:
        accounts.create_account(ctx, number=row["number"], name=row["name"], root=row["root"],
                                parent=row["parent"], account_type=row["role"])
    return {"accounts": len(rows)}


def apply_usa_chart(ctx: Ctx) -> dict:
    """Replace the base chart's leaves with the US chart's leaves.

    Refused when any posting exists. Keeps the 6 groups (1000-6000) and any
    tax liability accounts already seeded (by id, so a second run after rates
    keeps them); deletes every other leaf, then inserts the US leaf rows with
    fixed numbers. A second run replaces the same rows and returns the same
    count.
    """
    if _has_postings(ctx):
        raise Refusal("The chart cannot be replaced once postings exist.", "postings_exist")
    rate_table = _tax_rate_table()
    keep = {r[0] for r in ctx.conn.execute(select(rate_table.c.liability_account_id).where(
        rate_table.c.company_id == ctx.company_id)).all()}
    stmt = m.account.delete().where(m.account.c.company_id == ctx.company_id,
                                    m.account.c.is_group.is_(False))
    if keep:
        stmt = stmt.where(m.account.c.id.not_in(keep))
    ctx.conn.execute(stmt)
    rows = _chart_rows()
    for row in rows:
        accounts.create_account(ctx, number=row["number"], name=row["name"], root=row["root"],
                                parent=row["parent"], account_type=row["role"])
    return {"accounts": len(rows)}


def _rate_text(value) -> str:
    """Stored percent text for a rates-row rate (our data holds strings)."""
    if isinstance(value, str):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    text = repr(float(value))
    return text


def seed_usa_rates(ctx: Ctx, checked_only: bool = False) -> dict:
    """Seed the named US state rates with their liability accounts.

    Each rates row becomes one ``tax_rate`` row (kind sale, percent, price
    excluded) plus its liability account 2210+ taken with the number
    allocator. Names that already exist (case-insensitive) are skipped, so a
    second run changes nothing. With ``checked_only``, rows whose source is
    null ("not checked") are skipped; when none are checked the result holds
    no names. Returns the names seeded by this call, in file order.
    """
    if _has_postings(ctx):
        raise Refusal("Rates cannot be seeded once postings exist.", "postings_exist")
    rate_table = _tax_rate_table()
    have = {r.casefold() for r in ctx.conn.execute(select(rate_table.c.name).where(
        rate_table.c.company_id == ctx.company_id)).scalars().all()}
    seeded: list[str] = []
    for row in _rates_rows():
        name = row["name"]
        if checked_only and not row.get("source"):
            continue
        if name.casefold() in have:
            continue
        number = accounts.next_account_number(ctx, ACCOUNT_LOW, ACCOUNT_HIGH, step=1)
        acct = accounts.create_account(ctx, number=number, name=f"{ACCOUNT_PREFIX}{name}",
                                       root="liability", parent="2000", account_type=None)
        checked_on = row.get("checked_on")
        ctx.conn.execute(rate_table.insert().values(
            id=new_id(), company_id=ctx.company_id, name=name, kind="sale", type="percent",
            rate=_rate_text(row["rate"]), fixed_amount=None, price_included=False,
            start_date=None, end_date=None, active=True, liability_account_id=acct["id"],
            source=row.get("source"), checked_on=date.fromisoformat(checked_on) if checked_on else None))
        seeded.append(name)
        have.add(name.casefold())
    return {"rates": seeded}
