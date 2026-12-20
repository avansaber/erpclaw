"""Books for the kit tests: the demo books with Main Warehouse, and Circuit Board, Copper Wire and Motor Housing Unit
kept in stock by FIFO (Motor Housing Unit with no bill of materials yet); every card played through the door, and
the small readers the kit tests share."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import func, select

from erpclaw_core import door, ledger
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id
from erpclaw_stock import service as stock
from erpclaw_stock.service import Trusted

D = Decimal
MAIN = "Main Warehouse"
ITEMS = ("Circuit Board", "Copper Wire", "Motor Housing Unit")
STOCKED = date(2026, 10, 1)


class Kits:
    """The demo company, its owner at the door, and the ids of its warehouse and stock items by name."""

    def __init__(self, engine):
        self.engine = engine
        self.owner = door.person(engine)
        self.ids: dict[str, str] = {}
        with engine.begin() as conn:
            ctx = company_ctx(conn)
            self.company = ctx.company_id
            self.ids[MAIN] = stock.create_warehouse(ctx, MAIN, default=True)
            for name in ITEMS:
                self.ids[name] = self.item_id(conn, name)
                stock.make_stock_item(ctx, self.ids[name], "fifo")

    def item_id(self, conn, name: str) -> str:
        return conn.execute(select(m.item.c.id).where(m.item.c.company_id == self.company,
                                                      m.item.c.name == name)).scalar_one()

    def ctx(self, conn):
        return company_ctx(conn, company_id=self.company)

    # ---------------------------------------------------------------- the door

    def act(self, action: str, **fields) -> dict:
        return door.act(self.engine, action, fields, self.owner)

    def card(self, action: str, **fields) -> dict:
        card = self.act(action, **fields)
        assert card["kind"] == "card", card
        return card

    def approve(self, card: dict) -> dict:
        return door.approve(self.engine, card["card_id"], card["digest"], self.owner)

    def play(self, action: str, **fields) -> dict:
        posted = self.approve(self.card(action, **fields))
        assert posted["kind"] == "posted", posted
        return posted

    def refused(self, action: str, **fields) -> dict:
        out = self.act(action, **fields)
        assert out["kind"] == "refusal", out
        return out

    def read(self, action: str, **fields) -> dict:
        out = self.act(action, **fields)
        assert out["kind"] == "read", out
        return out

    def bom(self, finished: str, *lines: tuple[str, str]) -> dict:
        """A bill of materials saved by card, by item and warehouse names."""
        return self.play("mfg_bom_save", finished_item=finished, warehouse=MAIN,
                         lines=[{"component": c, "qty": q} for c, q in lines])

    @staticmethod
    def rows(card: dict) -> list[tuple[str, str]]:
        """The card's rows as the door shows them: (label, value), in card order."""
        return [(row["label"], row["value"]) for row in card["rows"]]

    # ---------------------------------------------------------------- the starting stock

    def receive(self, name: str, qty: str, rate: str, when: date = STOCKED, **fields) -> None:
        """Goods received into Main Warehouse through the stock service's goods-in path, as a buying plugin does:
        the lines, then their one posting with the counter line on stock received not billed."""
        trusted = Trusted("the kit tests' starting stock")
        voucher = f"gr-{new_id()[:8]}"
        with self.engine.begin() as conn:
            ctx = self.ctx(conn)
            out = stock.receive_in(ctx, "purchase_receipt", voucher, when, [
                {"item": self.ids[name], "warehouse": self.ids[MAIN], "qty": qty, "rate": rate, **fields}],
                trusted=trusted)
            lines = [ledger.Line(x["account"], debit=D(x["debit"]), credit=D(x["credit"]))
                     for x in out["ledger_lines"]]
            held = ledger.account_by_type(ctx, "stock_received_not_billed")["id"]
            ledger.post(ctx, when, "purchase_receipt", voucher,
                        lines + [ledger.Line(held, credit=sum((x.debit for x in lines), D(0)))])
            trusted.verify(ctx)

    # ---------------------------------------------------------------- reading the books

    def held(self, name: str) -> tuple[str, Decimal]:
        """What Main Warehouse holds of the item: the quantity as text, and the value."""
        with self.engine.connect() as conn:
            qty, value = stock.on_hand(self.ctx(conn), self.ids[name], self.ids[MAIN])
        return stock.qty_text(qty), value

    def posting(self, voucher_type: str, voucher_id: str) -> list[tuple[str, str, Decimal, Decimal]]:
        """(account number, account type, debit, credit) for each line of a voucher's posting, in line order."""
        le, p, a = m.ledger_entry, m.posting, m.account
        with self.engine.connect() as conn:
            return [tuple(r) for r in conn.execute(
                select(a.c.number, a.c.account_type, le.c.debit, le.c.credit).join(p, p.c.id == le.c.posting_id)
                .join(a, a.c.id == le.c.account_id).where(p.c.company_id == self.company,
                                                          p.c.voucher_type == voucher_type,
                                                          p.c.voucher_id == voucher_id).order_by(le.c.line_no))]

    def postings(self, voucher_type: str) -> int:
        with self.engine.connect() as conn:
            return conn.execute(select(func.count()).select_from(m.posting).where(
                m.posting.c.company_id == self.company, m.posting.c.voucher_type == voucher_type)).scalar_one()

    def net(self, account_type: str) -> Decimal:
        """The net debit of every account of the type."""
        le, a = m.ledger_entry, m.account
        with self.engine.connect() as conn:
            rows = conn.execute(select(le.c.debit, le.c.credit).join(a, a.c.id == le.c.account_id).where(
                le.c.company_id == self.company, a.c.account_type == account_type)).all()
        return sum((D(r.debit) - D(r.credit) for r in rows), D(0))

    def main_account(self) -> str:
        with self.engine.connect() as conn:
            wh = stock.warehouse(self.ctx(conn), self.ids[MAIN])
            return conn.execute(select(m.account.c.number).where(m.account.c.id == wh["account_id"])).scalar_one()

    def verified(self) -> None:
        with self.engine.connect() as conn:
            assert stock.verify_stock(self.ctx(conn)) == []
