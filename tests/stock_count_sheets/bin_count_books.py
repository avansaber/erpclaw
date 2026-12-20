"""Books for the count tests in warehouses with bins, every step through the door: the demo books with Main Warehouse
as the default and a supplier, and the readers the tests share (card figures, what each place holds, a head)."""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import door, masters
from erpclaw_core.common import company_ctx
from erpclaw_core.db import read_only
from erpclaw_stock import service as stock, tables as t
from erpclaw_stock.bins import bin_quantities

D = Decimal
DAY = "2026-11-15"
HOME = "Main Warehouse"
SUPPLIER = "Elm Bearing Foundry"


class Door:
    """The owner at the door of the demo books."""

    def __init__(self, engine):
        self.engine, self.owner = engine, door.person(engine, "owner")

    def card(self, action: str, **fields) -> dict:
        shown = door.act(self.engine, action, fields, self.owner)
        assert shown["kind"] == "card", shown
        return shown

    def approve(self, shown: dict) -> dict:
        out = door.approve(self.engine, shown["card_id"], shown["digest"], self.owner)
        assert out["kind"] == "posted", out
        return out

    def post(self, action: str, **fields) -> tuple[dict, dict]:
        shown = self.card(action, **fields)
        return shown, self.approve(shown)

    def refused(self, action: str, **fields) -> dict:
        out = door.act(self.engine, action, fields, self.owner)
        assert out["kind"] == "refusal", out
        return out

    def ledger_lines(self) -> int:
        from erpclaw_core import models as m
        from sqlalchemy import func

        with read_only(self.engine) as conn:
            return conn.execute(select(func.count()).select_from(m.ledger_entry)).scalar_one()

    def places(self, item: str, warehouse: str = HOME) -> dict[str, Decimal]:
        """What each bin of the warehouse holds of the item, and the stock outside bins, by code."""
        with read_only(self.engine) as conn:
            ctx = company_ctx(conn)
            wh = next(row["id"] for row in stock.warehouses(ctx) if row["name"] == warehouse)
            found = bin_quantities(ctx, masters.find_item(ctx, item)["id"], wh)
        return {**{p["code"]: p["qty"] for p in found["bins"]}, "unassigned": found["unassigned"]["qty"]}

    def head(self, item: str, warehouse: str = HOME) -> tuple[Decimal, Decimal]:
        """The item's quantity and value in the warehouse."""
        with read_only(self.engine) as conn:
            ctx = company_ctx(conn)
            wh = next(row["id"] for row in stock.warehouses(ctx) if row["name"] == warehouse)
            row = conn.execute(select(t.head.c.qty, t.head.c.value).where(
                t.head.c.company_id == ctx.company_id, t.head.c.warehouse_id == wh,
                t.head.c.item_id == masters.find_item(ctx, item)["id"])).one()
        return row.qty, row.value


def books(engine, monkeypatch) -> Door:
    """The demo books on the count day, with Main Warehouse as the default and a supplier, by their cards."""
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    b = Door(engine)
    b.post("add_warehouse", name=HOME, default=True)
    b.post("add_supplier", name=SUPPLIER)
    return b


def item(b: Door, name: str, method: str = "moving_average", **marks) -> None:
    """A stock item, each counted unit an each."""
    b.post("add_item", name=name, price="20.00", unit="each", kind="stock", valuation_method=method, **marks)


def received(b: Door, *lines: dict, warehouse: str = HOME) -> None:
    """Goods received from the supplier, still owed."""
    b.post("record_goods_received", supplier=SUPPLIER, warehouse=warehouse, settlement="still_owed",
           lines=list(lines))


def binned(b: Door, *codes: str, warehouse: str = HOME) -> None:
    for code in codes:
        b.post("add_bin", warehouse=warehouse, code=code)


def put(b: Door, name: str, quantity: str, to_bin: str, warehouse: str = HOME, from_bin: str | None = None) -> None:
    """Move the item into the bin, from the stock outside bins unless `from_bin` names one."""
    fields = {"warehouse": warehouse, "item": name, "quantity": quantity, "to_bin": to_bin}
    if from_bin is not None:
        fields["from_bin"] = from_bin
    b.post("move_between_bins", **fields)


def figures(shown: dict) -> dict[str, list[str]]:
    """The card's rows that record figures, by label."""
    return {row["label"]: row["amounts"] for row in shown["rows"] if row["amounts"]}


def ledger(posted: dict) -> list[tuple[str, str, str]]:
    """The posted answer's ledger lines as (account, side, amount)."""
    return [(line["account"], line["side"], line["amount"]) for posting in posted["ledger"]
            for line in posting["lines"]]
