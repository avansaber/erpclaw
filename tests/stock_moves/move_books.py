"""Books for the stock move tests.

A fresh company from the stock fixtures' helper (its warehouses Main Warehouse and Leeds, its items and their
receipts), goods received with lots or serials through the stock service's goods-in path as a buying plugin does, and
every card of the tests (a move, a cancel, a request, an item's marks, a unit) played through the real approval path.
"""
from __future__ import annotations

import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "stock"))

from sqlalchemy import func, select  # noqa: E402

from erpclaw_core import approvals, ledger  # noqa: E402
from erpclaw_core import models as m  # noqa: E402
from erpclaw_core.common import new_id  # noqa: E402
from erpclaw_core.money import fmt_qty  # noqa: E402
from erpclaw_core.plugins import REGISTRY  # noqa: E402
from erpclaw_stock import service as stock  # noqa: E402
from erpclaw_stock import tables as t  # noqa: E402
from erpclaw_stock.service import Trusted  # noqa: E402
from stock_fixtures import Books  # noqa: E402

D = Decimal
DAY = date(2026, 10, 20)  # the receipts; a move left undated takes today, 26 Oct 2026
TODAY = "2026-10-26"
MAIN, LEEDS = "@wh:main", "@wh:leeds"


def make_books(engine, name: str, currency: str = "USD", items: dict | None = None, receipts=(),
               leeds_account: str = "@acct:inv") -> Books:
    """A fresh company with Main Warehouse and Leeds, the items by valuation method, and each receipt (item, quantity,
    rate) into Main Warehouse on DAY, in order."""
    before = [{"op": "receive", "voucher": f"@v:r{n}", "item": item, "warehouse": MAIN, "qty": qty, "rate": rate,
               "date": DAY.isoformat()} for n, (item, qty, rate) in enumerate(receipts, 1)]
    return Books(engine, {"name": name, "before": before, "books": {
        "currency": currency, "default_warehouse": MAIN,
        "items": items or {"@item:widget": {"method": "fifo"}},
        "warehouses": {MAIN: {"name": "Main Warehouse", "account": "@acct:inv"},
                       LEEDS: {"name": "Leeds", "account": leeds_account}}}})


def propose(books: Books, args: dict, contract: str = "move_stock"):
    """The card of a write, or its refusal raised."""
    return approvals.propose(books.engine, REGISTRY.contracts[contract], args, company_id=books.company)


def play(books: Books, args: dict, contract: str = "move_stock"):
    """A card approved through the real path: the card and its committed outcome."""
    card = propose(books, args, contract)
    assert card.status == "card", (card.status, card.text)
    out = approvals.approve(books.engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text, out.data)
    return card, out


def mark(books: Books, item: str, **marks) -> None:
    """The item's marks set through the item card, as its owner sets them."""
    play(books, {"item": name(books, item), **marks}, "change_item")


def name(books: Books, item: str) -> str:
    with books.engine.connect() as conn:
        return conn.execute(select(m.item.c.name).where(m.item.c.company_id == books.company,
                                                        m.item.c.id == books.ids[item])).scalar_one()


def receive_in(books: Books, item: str, qty: str, rate: str, **fields) -> None:
    """Goods received into Main Warehouse through the stock service's goods-in path, as a buying plugin does: the
    lines, then its one posting with the counter line on stock received not billed."""
    trusted = Trusted("the move tests' goods received")
    voucher = f"gr-{new_id()[:8]}"
    with books.engine.begin() as conn:
        ctx = books.ctx(conn)
        out = stock.receive_in(ctx, "purchase_receipt", voucher, DAY, [
            {"item": books.ids[item], "warehouse": books.ids[MAIN], "qty": qty, "rate": rate, **fields}],
            trusted=trusted)
        lines = [ledger.Line(x["account"], debit=D(x["debit"]), credit=D(x["credit"])) for x in out["ledger_lines"]]
        held = ledger.account_by_type(ctx, "stock_received_not_billed")["id"]
        ledger.post(ctx, DAY, "purchase_receipt", voucher,
                    lines + [ledger.Line(held, credit=sum((x.debit - x.credit for x in lines), D(0)))])
        trusted.verify(ctx)


def held(books: Books, item: str, warehouse: str) -> tuple[str, Decimal]:
    """What the warehouse holds of the item: the quantity as text, and the value."""
    with books.engine.connect() as conn:
        qty, value = stock.on_hand(books.ctx(conn), books.ids[item], books.ids[warehouse])
    return fmt_qty(qty), value


def posted(books: Books, number: str, reversal: bool = False) -> list[tuple[str, str, Decimal]]:
    """The posting of a stock voucher by its number (or its reversal): each line's account number, side and
    amount, in line order."""
    with books.engine.connect() as conn:
        vid = conn.execute(select(t.voucher.c.id).where(t.voucher.c.company_id == books.company,
                                                        t.voucher.c.number == number)).scalar_one()
        original = conn.execute(select(m.posting.c.id).where(
            m.posting.c.company_id == books.company, m.posting.c.voucher_id == vid,
            m.posting.c.reverses_posting_id.is_(None))).scalar()
        if original is None:
            return []
        pid = original if not reversal else conn.execute(select(m.posting.c.id).where(
            m.posting.c.reverses_posting_id == original)).scalar_one()
        rows = conn.execute(select(m.account.c.number, m.ledger_entry.c.debit, m.ledger_entry.c.credit).join(
            m.account, m.account.c.id == m.ledger_entry.c.account_id).where(
            m.ledger_entry.c.posting_id == pid).order_by(m.ledger_entry.c.line_no)).all()
    return [(number, "debit", D(debit)) if D(debit) else (number, "credit", D(credit)) for number, debit, credit in rows]


def postings(books: Books) -> int:
    with books.engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(m.posting).where(
            m.posting.c.company_id == books.company)).scalar()


def verified(books: Books) -> None:
    """The stock books agree: each head with its entries, each account with its warehouses, each valued entry with
    its posting."""
    with books.engine.connect() as conn:
        ctx = books.ctx(conn)
        assert conn.execute(select(func.count()).select_from(t.entry).where(
            t.entry.c.company_id == books.company)).scalar() > 0
        assert stock.verify_stock(ctx) == []


def figures(card, label: str) -> list[str]:
    """The figures of the card's line with that label, in order."""
    return [a["value"] for a in card.card["amounts"] if a["where"] == "lines" and a["label"] == label]


def book_figures(card) -> list[str]:
    return [a["value"] for a in card.card["amounts"] if a["where"] == "books"]


def lines(card) -> dict[str, str]:
    return {label: text for label, text in card.card["lines"]}


def filled(card) -> list[tuple[str, str]]:
    return [(f["field"], f["value"]) for f in card.card.get("filled_in", [])]


def account_number(books: Books, sym: str) -> str:
    with books.engine.connect() as conn:
        return conn.execute(select(m.account.c.number).where(m.account.c.id == books.ids[sym])).scalar_one()


def demo_stock(engine) -> None:
    """The demo books with Main Warehouse and Leeds, Copper Wire kept in stock by FIFO, and 100 on hand in Main
    Warehouse at 12.00 from an approved opening stock card."""
    from erpclaw_core.common import company_ctx

    with engine.begin() as conn:
        ctx = company_ctx(conn)
        stock.create_warehouse(ctx, "Main Warehouse", default=True)
        stock.create_warehouse(ctx, "Leeds")
        item = conn.execute(select(m.item.c.id).where(m.item.c.company_id == ctx.company_id,
                                                      m.item.c.name == "Copper Wire")).scalar_one()
        stock.make_stock_item(ctx, item, "fifo")
    for contract, args in (("record_opening_stock", {"lines": [{"item": "Copper Wire", "warehouse": "Main Warehouse",
                                                                "quantity": "100", "rate": "12.00"}]}),
                           ("move_stock", {"source": "Main Warehouse", "target": "Leeds",
                                           "lines": [{"item": "Copper Wire", "quantity": "30"}]})):
        card = approvals.propose(engine, REGISTRY.contracts[contract], args)
        assert card.status == "card", (card.status, card.text)
        assert approvals.approve(engine, card.approval_id, card.digest).status == "committed"
