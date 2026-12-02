"""Whether an item may be bought or sold.

A blocked or discontinued item is refused on new lines with its
replacement named. History keeps posting: delivery of an old order, a
credit note and the approval of an old draft are not new lines.
"""
from __future__ import annotations

from sqlalchemy import select

from . import models as m
from .common import Ctx, Refusal


def _display(item: dict) -> str:
    code = item.get("code")
    if code:
        return code
    return item.get("name") or ""


def item_allows(ctx: Ctx, item: dict | str, use: str, field: str | None = None) -> None:
    """Refuse when ``item`` may not be used for ``use`` (``buy`` or ``sell``).

    ``blocked_buy`` refuses buying, ``blocked_sale`` refuses selling, and
    ``blocked_all`` with ``discontinued`` refuse both. The refusal names the
    item and its replacement by code when each has one, else by name, and
    offers the replacement as the one choice on ``field`` when named.
    """
    if use not in ("buy", "sell"):
        raise ValueError("use is buy or sell")
    if isinstance(item, str):
        row = ctx.conn.execute(select(m.item).where(
            m.item.c.company_id == ctx.company_id, m.item.c.id == item)).mappings().first()
        if row is None:
            raise Refusal("That item is no longer in these books.", "item_unknown")
        item = dict(row)
    status = item.get("status") or "active"
    if status == "active":
        return None
    if status == "blocked_buy" and use == "sell":
        return None
    if status == "blocked_sale" and use == "buy":
        return None
    if status not in ("blocked_buy", "blocked_sale", "blocked_all", "discontinued"):
        return None
    shown = _display(item)
    if status == "discontinued":
        replaced_id = item.get("replaced_by")
        if replaced_id:
            rep = ctx.conn.execute(select(m.item).where(
                m.item.c.company_id == ctx.company_id,
                m.item.c.id == replaced_id)).mappings().first()
            if rep is not None:
                rep = dict(rep)
                rep_shown = _display(rep)
                rep_name = rep.get("name") or ""
                message = f"{shown} is discontinued. It is replaced by {rep_shown}."
                options = [rep_shown]
                choices = [{"label": rep_shown, "ref": rep_name}]
                if field is not None:
                    raise Refusal(message, "item_blocked", options, field=field, choices=choices)
                raise Refusal(message, "item_blocked", options, choices=choices)
        message = f"{shown} is discontinued."
        if field is not None:
            raise Refusal(message, "item_blocked", field=field)
        raise Refusal(message, "item_blocked")
    if status == "blocked_all":
        message = f"{shown} is blocked for buying and selling."
    elif status == "blocked_buy":
        message = f"{shown} is blocked for buying."
    else:
        message = f"{shown} is blocked for sale."
    if field is not None:
        raise Refusal(message, "item_blocked", field=field)
    raise Refusal(message, "item_blocked")
