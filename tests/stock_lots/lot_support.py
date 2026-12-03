"""Helpers for the lot and unit stock tests: the extra schema the tests need, and the
calls that move stock with lots through the service's trusted path. The serial
stock tests reuse this module and add their own serial schema on top.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import text

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id
from erpclaw_core.setup import create_company
from erpclaw_stock import service as stock
from erpclaw_stock.service import Trusted

D = Decimal
DAY = date(2026, 11, 15)


def setup_schema(engine) -> None:
    with engine.begin() as conn:
        conn.execute(text(
            "ALTER TABLE item ADD COLUMN IF NOT EXISTS lot_tracked BOOLEAN NOT NULL DEFAULT false"))
        conn.execute(text(
            "ALTER TABLE item ADD COLUMN IF NOT EXISTS lot_required_on VARCHAR(8) NOT NULL DEFAULT 'none'"))
        conn.execute(text("ALTER TABLE item ADD COLUMN IF NOT EXISTS shelf_life_days INTEGER"))
        conn.execute(text("ALTER TABLE item ADD COLUMN IF NOT EXISTS min_shelf_life_days INTEGER"))
        conn.execute(text("ALTER TABLE stock_ledger_entry ADD COLUMN IF NOT EXISTS lot_id VARCHAR(36)"))
        conn.execute(text("ALTER TABLE stock_ledger_entry ADD COLUMN IF NOT EXISTS unit VARCHAR(20)"))
        conn.execute(text("ALTER TABLE stock_ledger_entry ADD COLUMN IF NOT EXISTS unit_qty VARCHAR(40)"))
        conn.execute(text("ALTER TABLE stock_layer ADD COLUMN IF NOT EXISTS lot_id VARCHAR(36)"))
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS stock_lot (
                id VARCHAR(36) PRIMARY KEY,
                company_id VARCHAR(36) NOT NULL REFERENCES company(id),
                item_id VARCHAR(36) NOT NULL,
                number VARCHAR(60) NOT NULL,
                expiry_date DATE,
                created_at TIMESTAMPTZ NOT NULL,
                CONSTRAINT uq_stock_lot_company_id UNIQUE (company_id, id),
                CONSTRAINT uq_stock_lot_number UNIQUE (company_id, item_id, number),
                CONSTRAINT ck_stock_lot_number CHECK (number <> ''),
                CONSTRAINT fk_stock_lot_item FOREIGN KEY (company_id, item_id)
                    REFERENCES item(company_id, id)
            )"""))
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS uom (
                id VARCHAR(36) PRIMARY KEY,
                company_id VARCHAR(36) NOT NULL REFERENCES company(id),
                name VARCHAR(20) NOT NULL,
                category VARCHAR(20) NOT NULL,
                factor VARCHAR(40) NOT NULL,
                rounding INTEGER NOT NULL DEFAULT 2,
                CONSTRAINT uq_uom_company_id UNIQUE (company_id, id),
                CONSTRAINT uq_uom_name UNIQUE (company_id, name)
            )"""))


def make_books(engine, currency: str = "USD", method: str = "fifo"):
    company = create_company(engine, f"Lot Co {new_id()[:8]}", currency)
    with engine.begin() as conn:
        ctx = company_ctx(conn, company_id=company)
        wh = stock.create_warehouse(ctx, "Main Warehouse", default=True)
        jars = new_id()
        conn.execute(m.item.insert().values(
            id=jars, company_id=company, name="Glass Jar", unit="each",
            standard_rate="8", kind="stock"))
        conn.execute(text(
            "UPDATE item SET lot_tracked = true, lot_required_on = 'receipt' "
            "WHERE company_id = :c AND id = :i").bindparams(c=company, i=jars))
        stock.make_stock_item(ctx, jars, method)
        widgets = new_id()
        conn.execute(m.item.insert().values(
            id=widgets, company_id=company, name="Widget", unit="each",
            standard_rate="20", kind="stock"))
        stock.make_stock_item(ctx, widgets, method)
    return {"engine": engine, "company": company, "warehouse": wh, "jars": jars, "widgets": widgets}


def ctx_of(conn, books):
    return company_ctx(conn, company_id=books["company"])


def receive_lot(books, item, qty, rate, lot=None, expiry=None, unit=None, when=DAY):
    trusted = Trusted("the lot tests' receipt")
    voucher = f"gr-{new_id()[:8]}"
    with books["engine"].begin() as conn:
        ctx = ctx_of(conn, books)
        line = {"item": item, "warehouse": books["warehouse"], "qty": qty, "rate": rate}
        if lot is not None:
            line["lot"] = lot
        if expiry is not None:
            line["expiry"] = expiry
        if unit is not None:
            line["unit"] = unit
        out = stock.receive_in(ctx, "purchase_receipt", voucher, when, [line], trusted=trusted)
        ledger.post(ctx, when, "purchase_receipt", voucher, [
            ledger.Line(x["account"], debit=D(x["debit"]), credit=D(x["credit"]))
            for x in out["ledger_lines"]] + [
            ledger.Line(ledger.account_by_type(ctx, "stock_received_not_billed")["id"],
                        credit=sum((D(x["debit"]) - D(x["credit"]) for x in out["ledger_lines"]), D(0)))])
        trusted.verify(ctx)
    return voucher, out


def sell(books, item, qty, lot=None, use_expired=False, when=DAY):
    trusted = Trusted("the lot tests' sale")
    voucher = f"inv-{new_id()[:8]}"
    with books["engine"].begin() as conn:
        ctx = ctx_of(conn, books)
        line = {"item": item, "warehouse": books["warehouse"], "qty": qty}
        if lot is not None:
            line["lot"] = lot
        if use_expired:
            line["use_expired_lot"] = True
        out = stock.issue(ctx, "sales_invoice", voucher, when, [line], trusted=trusted)
        ledger.post(ctx, when, "sales_invoice", voucher, [
            ledger.Line(x["account"], debit=D(x["debit"]), credit=D(x["credit"]))
            for x in out["ledger_lines"]])
        trusted.verify(ctx)
    return voucher, out


def check_ok(books) -> None:
    from sqlalchemy import func, select

    from erpclaw_stock import tables as t

    with books["engine"].connect() as conn:
        ctx = ctx_of(conn, books)
        count = conn.execute(select(func.count()).select_from(t.entry).where(
            t.entry.c.company_id == books["company"])).scalar()
        assert count and count > 0
        assert stock.verify_stock(ctx) == []
