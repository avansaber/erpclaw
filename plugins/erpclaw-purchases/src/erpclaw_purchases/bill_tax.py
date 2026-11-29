"""Input-tax posting lines for supplier bills.

Both bill commit paths post the input tax the same way: one debit per tax
to that tax's own liability account, reducing what is owed. This module
builds those lines from (tax, amount) pairs: `bills.py` passes what
`tax.compute` returned, `submit.py` passes what the draft stored. It builds
lines only; every `ledger.post` stays in `bills.py` and `submit.py`.
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import or_, select

from erpclaw_core import ledger
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.db import metadata


def _active_tax_names(ctx: Ctx, table) -> list[str]:
    """The active purchase and both taxes valid today, sorted, each name once: the choices an unmatched tax name on a
    bill comes back with. A sale tax is never offered."""
    rows = ctx.conn.execute(select(table.c.name).where(
        table.c.company_id == ctx.company_id, table.c.active.is_(True), table.c.kind.in_(("purchase", "both")),
        or_(table.c.start_date.is_(None), table.c.start_date <= ctx.today),
        or_(table.c.end_date.is_(None), table.c.end_date >= ctx.today))).all()
    return sorted({row[0] for row in rows})


def input_tax_lines(ctx: Ctx, totals: list[tuple[str, str, Decimal]]) -> list[ledger.Line]:
    """One input-tax debit per tax to its own liability account, ordered by tax name.

    `totals` holds one (tax rate id, tax name, amount) per tax, already summed.
    The liability account comes from the tax plugin's rate table, read through
    core's table registry, never an import of its package.
    """
    if not totals:
        return []
    table = metadata.tables.get("tax_rate")
    if table is None:
        raise Refusal("Tax on bills is not switched on in these books.", "planned",
                      capability="planned.tax")
    rows = {row["id"]: row for row in ctx.conn.execute(select(table).where(
        table.c.company_id == ctx.company_id,
        table.c.id.in_([tax_id for tax_id, _, _ in totals]))).mappings()}
    lines = []
    for tax_id, name, amount in sorted(totals, key=lambda item: item[1]):
        row = rows.get(tax_id)
        if row is None:
            names = _active_tax_names(ctx, table)
            raise Refusal(f"I can't find a tax called '{name}'.", "tax_unknown", options=names,
                          field="tax", choices=[{"label": n, "ref": n} for n in names])
        lines.append(ledger.Line(row["liability_account_id"], debit=amount))
    return lines
