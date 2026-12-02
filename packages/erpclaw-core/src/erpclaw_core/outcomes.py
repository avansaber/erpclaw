"""A card's committed result by its operation key."""
from __future__ import annotations

import json

from sqlalchemy import select

from . import models as m
from .common import Ctx
from .contracts import Amount, Result


def committed_result(ctx: Ctx, key: str, *, contract: str | None = None) -> Result | None:
    """The whole stored result of the company's committed outcome row for `key`: its text, data, figures and
    amounts (a row stored without figures or amounts gives empty lists), or None when the company has no committed
    row for that key. With `contract`, only a row whose card is for that contract counts."""
    o, a = m.operation_outcome, m.approval
    query = select(o.c.result_json).where(o.c.key == key, o.c.company_id == ctx.company_id,
                                          o.c.status == "committed")
    if contract is not None:
        query = query.join(a, a.c.id == o.c.approval_id).where(a.c.contract == contract)
    raw = ctx.conn.execute(query).scalar_one_or_none()
    if raw is None:
        return None
    stored = json.loads(raw)
    return Result(stored.get("text") or "", stored.get("data") or {}, list(stored.get("figures") or []),
                  [Amount(**x) for x in stored.get("amounts") or []])
