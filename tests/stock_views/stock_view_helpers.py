"""Shared setup for the stock view tests: warehouses, items, suppliers, receipts and reads."""
from __future__ import annotations

import re
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import approvals, masters
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id
from erpclaw_core.money import fmt, to_decimal
from erpclaw_core.plugins import REGISTRY
from erpclaw_stock import service as stock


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


def receive(engine, cid, supplier, lines, day, warehouse=None, settlement="still_owed"):
    args = {"supplier": supplier, "lines": lines, "date": day, "settlement": settlement}
    if warehouse is not None:
        args["warehouse"] = warehouse
    card = approvals.propose(engine, REGISTRY.contracts["record_goods_received"], args, company_id=cid)
    assert card.status == "card", card.text
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out.text
    return out


def sell(engine, cid, customer, item, qty, warehouse=None):
    line = {"item": item, "quantity": qty, "rate": "20.00"}
    if warehouse is not None:
        line["warehouse"] = warehouse
    card = approvals.propose(engine, REGISTRY.contracts["create_invoice"], {"customer": customer, "items": [line]},
                             company_id=cid)
    assert card.status == "card", card.text
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out.text
    return out


def read_list_stock(engine, cid, **fields):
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


def _figure(text: str) -> re.Pattern:
    return re.compile(rf"(?<![\d.,]){re.escape(text)}(?![\d]|[.,]\d)")


def shown_figure(kind: str, value: str, currency: str) -> str:
    """How an amount reads in its answer's text: money at money scale, a quantity as typed."""
    if kind == "amount":
        return fmt(to_decimal(value), currency)
    return value


def figures_in_order(text: str, amounts, currency: str) -> bool:
    """Every amount's shown figure stands in the text, in order, as the door's answer check asks."""
    at = 0
    for a in amounts:
        hit = _figure(shown_figure(a.kind, a.value, currency)).search(text, at)
        if hit is None:
            return False
        at = hit.end()
    return True


def amount_rows(amounts) -> list[tuple[str, str | None, str]]:
    return [(a.what, a.of, a.value) for a in amounts]


def extra_stock_account(engine, cid, number, name) -> str:
    """A second inventory account beside the chart's own, as the stock fixtures make them."""
    with engine.begin() as conn:
        parent = conn.execute(select(m.account.c.parent_id).where(
            m.account.c.company_id == cid, m.account.c.number == "1300")).scalar_one()
        aid = new_id()
        conn.execute(m.account.insert().values(id=aid, company_id=cid, number=number, name=name,
                                              root_type="asset", account_type="stock", is_group=False,
                                              parent_id=parent, normal_side="debit"))
    return aid
