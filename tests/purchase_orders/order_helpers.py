"""Shared setup for the purchase order tests: suppliers, stock marks and direct card calls.

The order contract is played through its own preview and commit, never through
the door's registry: registration finds the module on its own. Master rows come
from the core's own writers; only the supplier hold is stored directly, as the
change card stores it.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import masters
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_purchases import orders

SUPPLIER = "Elm Bearing Foundry"
WIRE = "Copper Wire"
BOARD = "Circuit Board"
DELIVERY = "2026-11-20"
ACCOUNT = "Electricity"


def context(conn):
    return company_ctx(conn)


def add_supplier(ctx, name: str = SUPPLIER, **fields) -> dict:
    """A supplier through the core writer, with the record's fields as given."""
    pid = masters.create_party(ctx, "supplier", name, **fields)
    return dict(ctx.conn.execute(select(m.party).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == pid)).mappings().one())


def hold_supplier(ctx, supplier_id: str, until: date | None) -> None:
    """The supplier on hold, lifting on the date given, as the change card stores it."""
    ctx.conn.execute(m.party.update().where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == supplier_id).values(
        on_hold=True, hold_until=until))


def add_item(ctx, name: str, rate: str = "28.00", **fields) -> dict:
    iid = masters.create_item(ctx, name, Decimal(rate), **fields)
    return dict(ctx.conn.execute(select(m.item).where(
        m.item.c.company_id == ctx.company_id, m.item.c.id == iid)).mappings().one())


def make_stock(ctx, name: str) -> dict:
    """The item kept in stock from now on, as the stock plugin marks it."""
    item = masters.find_item(ctx, name)
    masters.mark_stock_item(ctx, item["id"])
    return dict(ctx.conn.execute(select(m.item).where(
        m.item.c.company_id == ctx.company_id, m.item.c.id == item["id"])).mappings().one())


def preview(ctx, args: dict):
    return orders.preview(ctx, orders.CreatePurchaseOrder.model_validate(args))


def commit(ctx, args: dict, key: str = "key-order-1"):
    return orders.commit(ctx, orders.CreatePurchaseOrder.model_validate(args), key)


def card_rows(card) -> dict:
    """The card's rows by label, from the preview's card object."""
    return {label: value for label, value in card.lines}


def row_figures(card) -> dict:
    """Each row label's recorded figures, in card order."""
    out: dict[str, list] = {}
    for amount in card.amounts:
        if amount.where == "lines":
            out.setdefault(amount.label, []).append(amount.value)
    return out


def stored_order(ctx, number: str) -> dict:
    from erpclaw_purchases import order_tables as ot

    return dict(ctx.conn.execute(select(ot.purchase_order).where(
        ot.purchase_order.c.company_id == ctx.company_id,
        ot.purchase_order.c.number == number)).mappings().one())


def stored_lines(ctx, order_id: str) -> list[dict]:
    from erpclaw_purchases import order_tables as ot

    return [dict(r) for r in ctx.conn.execute(select(ot.purchase_order_line).where(
        ot.purchase_order_line.c.company_id == ctx.company_id,
        ot.purchase_order_line.c.order_id == order_id).order_by(
        ot.purchase_order_line.c.line_no)).mappings()]
