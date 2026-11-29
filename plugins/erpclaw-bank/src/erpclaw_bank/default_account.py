"""The bank plugin's default-account read service: the live default bank leaf, if one is marked."""
from __future__ import annotations

from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx
from erpclaw_core.contracts import ServiceModel

from . import tables as t


class DefaultAccountIn(ServiceModel):
    pass


class DefaultAccount(ServiceModel):
    id: str
    number: str
    name: str
    Detail: str


class DefaultAccountOut(ServiceModel):
    account: DefaultAccount | None


def default_account(ctx: Ctx, inp: DefaultAccountIn) -> dict:
    """The live, non-group, non-frozen bank leaf of this company whose detail row is marked as the default;
    lowest number wins; None when nothing is marked. SELECT-only."""
    row = ctx.conn.execute(
        select(m.account.c.id, m.account.c.number, m.account.c.name,
               t.detail.c.id.label("detail_id"))
        .join(t.detail, (t.detail.c.company_id == m.account.c.company_id)
              & (t.detail.c.account_id == m.account.c.id))
        .where(m.account.c.company_id == ctx.company_id,
               m.account.c.account_type == "bank",
               m.account.c.is_group.is_(False),
               m.account.c.frozen.is_(False),
               t.detail.c.company_id == ctx.company_id,
               t.detail.c.is_default.is_(True))
        .order_by(m.account.c.number).limit(1)).mappings().first()
    if row is None:
        return {"account": None}
    return {"account": {"id": row["id"], "number": row["number"], "name": row["name"],
                        "Detail": row["detail_id"]}}
