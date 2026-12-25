"""Books for the landed-cost tests: warehouses, stock items, freight and the cards.

A company from the `engine` fixture gains Main Warehouse, stock items, a
supplier and the Freight In account; every document of the tests (a goods
receipt, a sale, a freight bill, a landed cost) plays through the real
approval path. Reads go through the contracts' own functions.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import approvals, ledger, masters
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id
from erpclaw_core.plugins import REGISTRY
from erpclaw_stock import service as stock

DAY = "2026-10-20"
TODAY = "2026-10-26"
SUPPLIER = "Elm Bearing Foundry"
CUSTOMER = "Acme Corporation"


def company(engine) -> str:
    with engine.connect() as conn:
        return conn.execute(select(m.company.c.id)).scalar_one()


def make_warehouse(engine, cid, name, account=None, default=False) -> str:
    with engine.begin() as conn:
        return stock.create_warehouse(company_ctx(conn, company_id=cid), name, account, default=default)


def make_item(engine, cid, name, rate="20.00", unit="each", method="fifo", **fields) -> str:
    with engine.begin() as conn:
        ctx = company_ctx(conn, company_id=cid)
        iid = masters.create_item(ctx, name, Decimal(rate), unit, **fields)
        stock.make_stock_item(ctx, iid, method, None)
    return iid


def make_supplier(engine, cid, name) -> str:
    with engine.begin() as conn:
        return masters.create_party(company_ctx(conn, company_id=cid), "supplier", name)


def propose(engine, cid, args: dict, contract: str = "add_landed_cost"):
    """The card of a write, or its refusal raised."""
    return approvals.propose(engine, REGISTRY.contracts[contract], args, company_id=cid)


def play(engine, cid, args: dict, contract: str = "add_landed_cost"):
    """A card approved through the real path: the card and its committed outcome."""
    card = propose(engine, cid, args, contract)
    assert card.status == "card", (card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text, out.data)
    return card, out


def setup_books(engine, cid, method: str = "fifo") -> dict:
    """Main Warehouse, Widget and Gizmo kept in stock, the supplier and Freight In."""
    make_warehouse(engine, cid, "Main Warehouse", default=True)
    make_item(engine, cid, "Widget", rate="12.00", method=method)
    make_item(engine, cid, "Gizmo", rate="40.00", method=method)
    make_supplier(engine, cid, SUPPLIER)
    play(engine, cid, {"name": "Freight In", "parent": "6000", "number": "6010"}, "add_account")
    return {"company": cid}


def receive_gr(engine, cid, lines, day: str = DAY, warehouse: str = "Main Warehouse"):
    """Goods received from the supplier, still owed."""
    return play(engine, cid, {"supplier": SUPPLIER, "lines": lines, "settlement": "still_owed",
                              "warehouse": warehouse, "date": day}, "record_goods_received")


def sell(engine, cid, item: str, qty: str, rate: str, warehouse: str | None = None):
    """An invoice selling stock to the customer."""
    line = {"item": item, "quantity": qty, "rate": rate}
    if warehouse is not None:
        line["warehouse"] = warehouse
    return play(engine, cid, {"customer": CUSTOMER, "items": [line]}, "create_invoice")


def record_bill(engine, cid, lines, day: str = DAY, **fields):
    """A freight bill from the supplier, submitted unless asked as a draft."""
    args = {"supplier": SUPPLIER, "lines": lines, "date": day}
    args.update(fields)
    return play(engine, cid, args, "record_bill")


def figures(card, label: str) -> list[str]:
    """The figures of the card's line with that label, in order."""
    return [a["value"] for a in card.card["amounts"] if a["where"] == "lines" and a["label"] == label]


def book_figures(card) -> list[str]:
    return [a["value"] for a in card.card["amounts"] if a["where"] == "books"]


def filled(card) -> list[tuple[str, str]]:
    return [(f["field"], f["value"]) for f in card.card.get("filled_in", [])]


def head_of(engine, cid, item: str, warehouse: str) -> tuple[str, str]:
    """What the warehouse holds of the item: the quantity and the value as text."""
    from erpclaw_core.money import fmt, fmt_qty

    with engine.connect() as conn:
        ctx = company_ctx(conn, company_id=cid)
        item_id = conn.execute(select(m.item.c.id).where(
            m.item.c.company_id == cid, m.item.c.name == item)).scalar_one()
        wh_id = next(w["id"] for w in stock.warehouses(ctx) if w["name"] == warehouse)
        qty, value = stock.on_hand(ctx, item_id, wh_id)
    return fmt_qty(qty), fmt(value, ctx.currency)


def landed_posting(engine, cid, number: str) -> list[tuple[str, str, str]]:
    """The posting of a landed-cost voucher by its number: account number, side, amount, sorted."""
    from erpclaw_stock import tables as t

    from erpclaw_core.common import Refusal

    with engine.connect() as conn:
        ctx = company_ctx(conn, company_id=cid)
        voucher_id = conn.execute(select(t.landed_cost.c.id).where(
            t.landed_cost.c.company_id == cid, t.landed_cost.c.number == number)).scalar_one()
        try:
            posting = ledger.posting_for_voucher(ctx, "stock_landed_cost", voucher_id)
        except Refusal:
            return []
        rows = conn.execute(select(m.ledger_entry).where(
            m.ledger_entry.c.posting_id == posting["id"]).order_by(m.ledger_entry.c.id)).mappings()
        out = []
        for row in rows:
            num = conn.execute(select(m.account.c.number).where(
                m.account.c.id == row["account_id"])).scalar_one()
            side = "debit" if row["debit"] else "credit"
            out.append((num, side, format(row["debit"] or row["credit"], "f")))
    return sorted(out)


def check_ok(engine, cid) -> None:
    """The stock books agree."""
    with engine.connect() as conn:
        assert stock.verify_stock(company_ctx(conn, company_id=cid)) == []


def read_landed(engine, cid, **fields):
    from erpclaw_stock import landed_cost as landed

    with engine.connect() as conn:
        return landed.run_list_landed_costs(
            company_ctx(conn, company_id=cid), landed.ListLandedCosts(**fields))


def read_stock(engine, cid, **fields):
    from erpclaw_core.contracts import check_answer
    from erpclaw_stock import stock_views as views

    with engine.connect() as conn:
        out = views.list_stock(company_ctx(conn, company_id=cid), views.ListStock(**fields))
    check_answer(views.LIST_STOCK, out)  # the amounts stand in the order of the text, as the door asks
    return out


def read_vs_books(engine, cid):
    from erpclaw_stock import stock_views as views

    with engine.connect() as conn:
        return views.stock_vs_books(company_ctx(conn, company_id=cid), views.StockVsBooks())


def amount_rows(amounts) -> list[tuple[str, str | None, str]]:
    return [(a.what, a.of, a.value) for a in amounts]


def extra_stock_account(engine, cid, number, name) -> str:
    """A second inventory account beside the chart's own."""
    with engine.begin() as conn:
        parent = conn.execute(select(m.account.c.parent_id).where(
            m.account.c.company_id == cid, m.account.c.number == "1300")).scalar_one()
        aid = new_id()
        conn.execute(m.account.insert().values(id=aid, company_id=cid, number=number, name=name,
                                              root_type="asset", account_type="stock", is_group=False,
                                              parent_id=parent, normal_side="debit"))
    return aid


def lock_through(engine, cid, day: str) -> None:
    """Freeze the books through the day's date."""
    with engine.begin() as conn:
        ledger.lock_through(company_ctx(conn, company_id=cid), date.fromisoformat(day))
