"""Books for the document tests: the packing tests' books (Main Warehouse, the default, holding 100 Widget at 12.00,
and three customers), with a document number's hub model, its text, HTML and PDF, and the company day of a pick
list or package row."""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

TESTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TESTS / "warehouse_packing"))

from packing_books import (amounts, approved, binned, confirm, deliver, fresh, order, pack, pick,  # noqa: E402,F401
                           picked, read, receive_goods, slip, tracked_item)
from sales_books import Books  # noqa: E402
from sqlalchemy import select  # noqa: E402

from erpclaw_core.common import company_ctx  # noqa: E402
from erpclaw_core.dates import day_of_timestamp  # noqa: E402
from erpclaw_core.db import read_only  # noqa: E402
from erpclaw_core.documents import DocumentModel, branding, registry, render_html, render_pdf, render_text  # noqa: E402
from erpclaw_warehouse import tables as t  # noqa: E402


def model(b: Books, number: str) -> DocumentModel:
    """The hub's model of a document number, on a read-only connection as the page route reads it."""
    with read_only(b.engine) as conn:
        return registry.resolve(company_ctx(conn, company_id=b.company), number)


def forms(b: Books, number: str) -> tuple[DocumentModel, str, str, tuple[bytes, dict]]:
    """A document number's model with its text, its HTML, and its PDF bytes with their render inputs, as the hub
    renders them."""
    with read_only(b.engine) as conn:
        ctx = company_ctx(conn, company_id=b.company)
        found = registry.resolve(ctx, number)
        brand = branding(ctx)
        return found, render_text(found, brand), render_html(found, brand), render_pdf(found, brand)


def company_name(b: Books) -> str:
    with b.engine.connect() as conn:
        return b.ctx(conn).company_name


def made_on(b: Books, table, number: str) -> date:
    """The company day a pick list or package row was made, by its number."""
    with b.engine.connect() as conn:
        stamp = conn.execute(select(table.c.created_at).where(table.c.company_id == b.company,
                                                              table.c.number == number)).scalar_one()
        return day_of_timestamp(company_ctx(conn, company_id=b.company), stamp.timestamp())


def pick_day(b: Books, number: str) -> date:
    return made_on(b, t.pick, number)


def package_day(b: Books, number: str) -> date:
    return made_on(b, t.package, number)
