"""The default taxes of the tills, for the tax app: it reads which form of a tax the counter prices use."""
import json

from sqlalchemy import select

from erpclaw_core.contracts import Service, ServiceModel

from . import tables as t


class TillTaxesIn(ServiceModel):
    pass


class TillTaxesOut(ServiceModel):
    names: list[str]


def till_taxes(ctx, inp):
    """Each tax name that a till holds as a default, once, in name order."""
    names = set()
    for held in ctx.conn.execute(select(t.till.c.default_taxes).where(t.till.c.company_id == ctx.company_id)).scalars():
        names.update(name for name in json.loads(held) if isinstance(name, str))
    return {"names": sorted(names)}


SERVICE = Service("till_taxes", "read", TillTaxesIn, TillTaxesOut, till_taxes)
