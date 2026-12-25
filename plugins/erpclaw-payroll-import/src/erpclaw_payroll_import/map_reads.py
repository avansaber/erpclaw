"""What the books ask of the payroll maps: the accounts that they name."""
from __future__ import annotations

from sqlalchemy import func, select

from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Service, ServiceModel

from . import tables as t


class MapAccountsIn(ServiceModel):
    pass


class MapAccount(ServiceModel):
    account_id: str
    newest: bool  # the newest version of its provider's map names it


class MapAccountsOut(ServiceModel):
    accounts: list[MapAccount]


def map_accounts(ctx: Ctx, inp: MapAccountsIn) -> dict:
    """Each account that any version of a payroll map names, and whether the newest version of its provider's map
    names it. The books read it to find wages that were open at the start (a credit there in the opening balance)
    and to offer the map's cost account for them."""
    pm, line = t.pay_map, t.pay_map_line
    newest = select(pm.c.provider, func.max(pm.c.version).label("version")).where(
        pm.c.company_id == ctx.company_id).group_by(pm.c.provider).subquery()
    rows = ctx.conn.execute(
        select(line.c.account_id, pm.c.provider, pm.c.version, newest.c.version.label("newest"))
        .join(pm, (pm.c.company_id == line.c.company_id) & (pm.c.id == line.c.map_id))
        .join(newest, newest.c.provider == pm.c.provider)
        .where(line.c.company_id == ctx.company_id)).all()
    found: dict[str, bool] = {}
    for r in rows:
        found[r.account_id] = found.get(r.account_id, False) or r.version == r.newest
    return {"accounts": [{"account_id": aid, "newest": found[aid]} for aid in sorted(found)]}


SERVICES = [Service("map_accounts", "read", MapAccountsIn, MapAccountsOut, map_accounts)]
