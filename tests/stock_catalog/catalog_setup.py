"""Made-up books for the category and catalog tests: items, warehouses and stock. This module holds no tests."""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import door, masters
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_stock import service as stock


def owner(engine):
    return door.person(engine)


def play(engine, who, action, fields, monkeypatch, day="2026-11-15"):
    """One change through the door: a card, then posted."""
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(engine, action, dict(fields), who)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], who)
    assert posted["kind"] == "posted", posted
    return card, posted


def read(engine, who, action, fields, monkeypatch, day="2026-11-15"):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    out = door.act(engine, action, dict(fields), who)
    assert out["kind"] == "read", out
    return out


def refuse(engine, who, action, fields, monkeypatch, day="2026-11-15"):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    out = door.act(engine, action, dict(fields), who)
    assert out["kind"] == "refusal", out
    return out


def add_item(engine, name, rate="0.40", unit="each", **columns):
    """An item by the engine's own helper; extra columns (code, status) pass through. Returns the item id."""
    with engine.begin() as conn:
        return masters.create_item(company_ctx(conn), name, Decimal(rate), unit, **columns)


def stock_item(engine, name, rate="0.40", unit="each", warehouse="Main Warehouse",
               method="moving_average", **columns):
    """A stock item with one warehouse holding it. Returns the item id."""
    item_id = add_item(engine, name, rate, unit, **columns)
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        names = [row["name"] for row in stock.warehouses(ctx)]
        if warehouse not in names:
            stock.create_warehouse(ctx, warehouse, default=not names)
        stock.make_stock_item(ctx, item_id, method)
    return item_id


def add_warehouse(engine, name, default=False):
    with engine.begin() as conn:
        stock.create_warehouse(company_ctx(conn), name, default=default)


def ensure_supplier(engine, who, monkeypatch, name="Elm Bearing Foundry"):
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        found = conn.execute(select(m.party.c.id).where(
            m.party.c.company_id == ctx.company_id, m.party.c.kind == "supplier",
            m.party.c.name == name)).first()
    if found is None:
        play(engine, who, "add_supplier", {"name": name}, monkeypatch)


def receive(engine, who, monkeypatch, item, quantity, rate="0.25", warehouse="Main Warehouse",
            day="2026-11-15"):
    """Goods received through the door, still owed. Returns the posted result."""
    ensure_supplier(engine, who, monkeypatch)
    _card, posted = play(engine, who, "record_goods_received",
                         {"supplier": "Elm Bearing Foundry",
                          "lines": [{"item": item, "quantity": quantity, "rate": rate}],
                          "settlement": "still_owed", "warehouse": warehouse}, monkeypatch, day)
    return posted


def open_stock(engine, who, monkeypatch, lines, day="2026-11-15"):
    """Opening stock through the door. Returns the posted result."""
    _card, posted = play(engine, who, "record_opening_stock", {"lines": lines}, monkeypatch, day)
    return posted


def amounts_by_name(out):
    """The read's amounts as (what, of) to value."""
    return {(a["what"], a["of"]): a["value"] for a in out["amounts"]}


def item_row(engine, name):
    """The stored item row by name, as a dict."""
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        return dict(conn.execute(select(m.item).where(
            m.item.c.company_id == ctx.company_id, m.item.c.name == name)).mappings().one())


def catalog_head(engine, name):
    """How the catalog names the item: its code and name when it holds a code, else its name."""
    row = item_row(engine, name)
    return f"{row['code']} {name}" if row.get("code") else name
