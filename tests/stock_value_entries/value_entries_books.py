"""Helpers for the value-only entry tests: books with two items, and the calls that
receive, sell, send back and revalue through the service's trusted path.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import func, select

from conftest import IS_SQLITE_RUN, empty_books, holds_a_company

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id
from erpclaw_core.setup import create_company
from erpclaw_stock import service as stock
from erpclaw_stock import tables as t
from erpclaw_stock.service import Trusted

D = Decimal
DAY = date(2026, 11, 15)


def make_books(engine, method: str = "fifo", currency: str = "USD"):
    if IS_SQLITE_RUN and holds_a_company(engine):
        engine = empty_books()
    company = create_company(engine, f"Value Co {new_id()[:8]}", currency)
    with engine.begin() as conn:
        ctx = company_ctx(conn, company_id=company)
        wh = stock.create_warehouse(ctx, "Main Warehouse", default=True)
        widget = new_id()
        conn.execute(m.item.insert().values(
            id=widget, company_id=company, name="Widget", unit="each",
            standard_rate="20", kind="stock"))
        stock.make_stock_item(ctx, widget, method)
        gizmo = new_id()
        conn.execute(m.item.insert().values(
            id=gizmo, company_id=company, name="Gizmo", unit="each",
            standard_rate="40", kind="stock"))
        stock.make_stock_item(ctx, gizmo, method)
        parent = conn.execute(select(m.account.c.id).where(
            m.account.c.company_id == company, m.account.c.number == "6000")).scalar_one_or_none()
        freight = new_id()
        conn.execute(m.account.insert().values(
            id=freight, company_id=company, number="6010", name="Freight In",
            root_type="expense", account_type=None, is_group=False, parent_id=parent,
            frozen=False, normal_side="debit"))
    return {"engine": engine, "company": company, "warehouse": wh,
            "widget": widget, "gizmo": gizmo, "method": method, "freight": freight}


def ctx_of(conn, books):
    return company_ctx(conn, company_id=books["company"])


def receive(books, item, qty, rate, when=DAY, voucher_type="purchase_receipt"):
    trusted = Trusted("the value tests' receipt")
    voucher = f"rc-{new_id()[:8]}"
    with books["engine"].begin() as conn:
        ctx = ctx_of(conn, books)
        out = stock.receive_in(ctx, voucher_type, voucher, when, [{
            "item": item, "warehouse": books["warehouse"], "qty": qty, "rate": rate,
        }], trusted=trusted)
        srnb = ledger.account_by_type(ctx, "stock_received_not_billed")["id"]
        total = sum((D(x["debit"]) - D(x["credit"]) for x in out["ledger_lines"]), D(0))
        ledger.post(ctx, when, voucher_type, voucher, [
            ledger.Line(x["account"], debit=D(x["debit"]), credit=D(x["credit"]))
            for x in out["ledger_lines"]] + [ledger.Line(srnb, credit=total)])
        trusted.verify(ctx)
    return voucher, out


def receive_internal(books, item, qty, rate, when=DAY):
    trusted = Trusted("the value tests' internal receipt")
    voucher = f"in-{new_id()[:8]}"
    with books["engine"].begin() as conn:
        ctx = ctx_of(conn, books)
        out = stock.receive(ctx, voucher, item, books["warehouse"], qty, rate, when,
                            trusted=trusted)
    return voucher, out


def sell(books, item, qty, when=DAY):
    trusted = Trusted("the value tests' sale")
    voucher = f"inv-{new_id()[:8]}"
    with books["engine"].begin() as conn:
        ctx = ctx_of(conn, books)
        out = stock.issue(ctx, "sales_invoice", voucher, when, [{
            "item": item, "warehouse": books["warehouse"], "qty": qty}], trusted=trusted)
        ledger.post(ctx, when, "sales_invoice", voucher, [
            ledger.Line(x["account"], debit=D(x["debit"]), credit=D(x["credit"]))
            for x in out["ledger_lines"]])
        trusted.verify(ctx)
    return voucher, out


def send_back(books, original_voucher, line, qty, when=DAY):
    trusted = Trusted("the value tests' return out")
    voucher = f"sb-{new_id()[:8]}"
    with books["engine"].begin() as conn:
        ctx = ctx_of(conn, books)
        out = stock.return_out(ctx, "purchase_return", voucher, when, original_voucher,
                               line, qty, trusted=trusted)
        srnb = ledger.account_by_type(ctx, "stock_received_not_billed")["id"]
        net = sum((D(x["debit"]) - D(x["credit"]) for x in out["ledger_lines"]), D(0))
        ledger.post(ctx, when, "purchase_return", voucher, [
            ledger.Line(x["account"], debit=D(x["debit"]), credit=D(x["credit"]))
            for x in out["ledger_lines"]] + [ledger.Line(srnb, debit=-net)])
        trusted.verify(ctx)
    return voucher, out


def add_value(books, lines, when=DAY, voucher_type="stock_landed_cost"):
    trusted = Trusted("the value tests' value entry")
    voucher = f"lc-{new_id()[:8]}"
    with books["engine"].begin() as conn:
        ctx = ctx_of(conn, books)
        out = stock.add_value(ctx, voucher_type, voucher, when, lines, trusted=trusted)
        total = sum((D(x["debit"]) - D(x["credit"]) for x in out["ledger_lines"]), D(0))
        ledger.post(ctx, when, voucher_type, voucher, [
            ledger.Line(x["account"], debit=D(x["debit"]), credit=D(x["credit"]))
            for x in out["ledger_lines"]] + [ledger.Line(books["freight"], credit=total)])
        trusted.verify(ctx)
    return voucher, out


def head_of(books, item):
    with books["engine"].connect() as conn:
        return stock.head(ctx_of(conn, books), item, books["warehouse"])


def entry_of(books, voucher, line_no=1):
    with books["engine"].connect() as conn:
        ctx = ctx_of(conn, books)
        return dict(ctx.conn.execute(select(t.entry).where(
            t.entry.c.company_id == books["company"], t.entry.c.voucher_id == voucher,
            t.entry.c.line_no == line_no)).mappings().one())


def groups_of(books, item):
    with books["engine"].connect() as conn:
        return stock.fifo_groups(ctx_of(conn, books), item, books["warehouse"])


def check_ok(books) -> None:
    with books["engine"].connect() as conn:
        ctx = ctx_of(conn, books)
        count = conn.execute(select(func.count()).select_from(t.entry).where(
            t.entry.c.company_id == books["company"])).scalar()
        assert count and count > 0
        assert stock.verify_stock(ctx) == []
