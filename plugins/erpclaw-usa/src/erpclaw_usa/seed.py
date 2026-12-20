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

from erpclaw_core import accounts, approval_scope
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, new_id
from erpclaw_core.db import metadata
from erpclaw_core.plugin_text import say
from erpclaw_core.plugins import call_service

OWNER_ONLY = True  # the runtime-policy scanner skips this module: the replace deletes account rows

DATA = Path(__file__).parent / "data"
ACCOUNT_PREFIX = "Tax payable \u2014 "  # matches the tax plugin's rate accounts
ACCOUNT_LOW, ACCOUNT_HIGH = 2210, 2299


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
                                parent=row["parent"], account_type=row["role"], normal_side=row.get("side"))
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
    facts = call_service(ctx, "usa", "tax.seed_rate_facts", {})
    keep = {row["liability_account_id"] for row in facts["rows"]}
    stmt = m.account.delete().where(m.account.c.company_id == ctx.company_id,
                                    m.account.c.is_group.is_(False))
    if keep:
        stmt = stmt.where(m.account.c.id.not_in(keep))
    ctx.conn.execute(stmt)
    rows = _chart_rows()
    for row in rows:
        accounts.create_account(ctx, number=row["number"], name=row["name"], root=row["root"],
                                parent=row["parent"], account_type=row["role"], normal_side=row.get("side"))
    return {"accounts": len(rows)}


def _rate_text(value) -> str:
    """Stored percent text for a rates-row rate (our data holds strings)."""
    if isinstance(value, str):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    text = repr(float(value))
    return text


def _new_rates(ctx: Ctx, existing_names, *, checked_only: bool) -> list[dict]:
    """Allocate one liability account per new, selected name, in file order."""
    have = {name.casefold() for name in existing_names}
    rates = []
    for row in _rates_rows():
        name = row["name"]
        if (checked_only and not row.get("source")) or name.casefold() in have:
            continue
        number = accounts.next_account_number(ctx, ACCOUNT_LOW, ACCOUNT_HIGH, step=1)
        acct = accounts.create_account(ctx, number=number, name=f"{ACCOUNT_PREFIX}{name}",
                                       root="liability", parent="2000", account_type=None)
        rates.append({"name": name, "rate": _rate_text(row["rate"]), "liability_account_id": acct["id"],
                      "source": row.get("source"), "checked_on": row.get("checked_on") or None})
        have.add(name.casefold())
    return rates


def seed_usa_rates(ctx: Ctx, checked_only: bool = False) -> dict:
    """Seed rates and their accounts together in a US app commit."""
    if _has_postings(ctx):
        raise Refusal("Rates cannot be seeded once postings exist.", "postings_exist")
    if approval_scope.committing(ctx) is None:
        raise Refusal(say("plugin_boundary_failed"), "service_outside_commit")
    facts = call_service(ctx, "usa", "tax.seed_rate_facts", {})
    rates = _new_rates(ctx, (row["name"] for row in facts["rows"]), checked_only=checked_only)
    if not rates:
        return {"rates": []}
    return call_service(ctx, "usa", "tax.add_rates", {"rates": rates})


def seed_country_setup(ctx: Ctx) -> dict:
    """The country slot runs in core's approved setup, which owns the service caller identity."""
    if approval_scope.committing(ctx) is None:
        raise Refusal(say("plugin_boundary_failed"), "service_outside_commit")
    chart = insert_usa_chart(ctx)
    rate_table = metadata.tables["tax_rate"]
    names = ctx.conn.execute(select(rate_table.c.name).where(
        rate_table.c.company_id == ctx.company_id)).scalars()
    rates = _new_rates(ctx, names, checked_only=True)
    for row in rates:
        checked_on = row["checked_on"]
        ctx.conn.execute(rate_table.insert().values(
            name=row["name"], rate=row["rate"], liability_account_id=row["liability_account_id"],
            source=row["source"], checked_on=date.fromisoformat(checked_on) if checked_on else None,
            id=new_id(), company_id=ctx.company_id, kind="sale", type="percent", fixed_amount=None,
            price_included=False, start_date=None, end_date=None, active=True))
    return {"accounts": chart["accounts"], "rates": [row["name"] for row in rates]}
