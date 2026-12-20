"""The year closes with the sales plugin off, reads the year's drafts through the sales read, and closes with no
stock package in the books."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import door, models as m
from erpclaw_core.plugins import call_service, disable_plugin, uninstall_plugin

from year_end_books import add_draft, books, close_direct, ctx_of, lock, owner, ready_2026  # noqa: F401


def _approve(books, owner, action: str, fields: dict) -> dict:
    card = door.act(books, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(books, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _item(read: dict, name: str) -> dict:
    return next(item for item in read["data"]["items"] if item["name"] == name)


def test_checklist_and_close_with_sales_off(books, owner):
    ready_2026(books)
    with books.begin() as conn:  # each needs sales and none has postings in these books
        for name in ("pos", "shop_link", "sales_documents", "payments", "warehouse"):
            disable_plugin(conn, name)
    _approve(books, owner, "switch_off_plugin", {"plugin": "sales"})
    read = door.act(books, "run_year_end_checklist", {"year": 2026}, owner)
    assert read["kind"] == "read", read
    assert _item(read, "drafts") == {"name": "drafts", "pass": True, "figure": "cannot check: sales is off"}
    assert read["data"]["ready"] is True, read["text"]
    posted = _approve(books, owner, "close_year", {"year": 2026})
    assert posted["ledger"], posted


def test_draft_invoices_service_lists_year_drafts(books, owner):
    ready_2026(books)
    first = add_draft(books, number="INV-2026-0041", total="400.00", posting_date=date(2026, 5, 4))
    second = add_draft(books, number="INV-2026-0042", total="150.00", posting_date=date(2026, 11, 20))
    add_draft(books, number="INV-2027-0001", total="75.00", posting_date=date(2027, 1, 5))
    with books.connect() as conn:
        out = call_service(ctx_of(conn), "year_end", "sales.draft_invoices",
                           {"start": "2026-01-01", "end": "2026-12-31"})
    assert out == {"rows": [
        {"id": first, "number": "INV-2026-0041", "total": "400.00", "posting_date": "2026-05-04"},
        {"id": second, "number": "INV-2026-0042", "total": "150.00", "posting_date": "2026-11-20"}]}
    read = door.act(books, "run_year_end_checklist", {"year": 2026}, owner)
    assert _item(read, "drafts") == {
        "name": "drafts", "pass": False,
        "figure": "2 draft documents dated in 2026: INV-2026-0041, INV-2026-0042, 550.00"}


def test_draft_invoices_service_counts_books_money(books, owner):
    from erpclaw_sales.tables import invoice

    iid = add_draft(books, number="INV-2026-0050", total="100.00", posting_date=date(2026, 6, 1))
    with books.begin() as conn:  # a foreign draft: 100.00 of its own currency is 125.00 in the books
        conn.execute(invoice.update().where(invoice.c.id == iid).values(functional_total=Decimal("125.00")))
        out = call_service(ctx_of(conn), "year_end", "sales.draft_invoices", {})
    assert [(r["number"], r["total"]) for r in out["rows"]] == [("INV-2026-0050", "125.00")]


def test_close_with_no_stock_package(books, owner):
    _approve(books, owner, "add_item", {"name": "Circuit Board", "price": "10.00", "unit": "each",
                                        "kind": "stock", "valuation_method": "fifo"})
    with books.connect() as conn:
        assert conn.execute(select(m.posting.c.id)).first() is None
    with books.begin() as conn:
        for name in ("warehouse", "manufacturing", "stock"):
            uninstall_plugin(conn, name)
    lock(books, date(2025, 12, 31))
    read = door.act(books, "run_year_end_checklist", {"year": 2025}, owner)
    assert read["kind"] == "read", read
    assert _item(read, "stock") == {"name": "stock", "pass": True, "figure": "no stock items"}
    assert read["data"]["ready"] is True, read["text"]
    card = door.act(books, "close_year", {"year": 2025}, owner)
    assert card["kind"] == "card", card
    assert door.approve(books, card["card_id"], card["digest"], owner)["kind"] == "posted"
    with books.connect() as conn:
        status = conn.execute(select(m.fiscal_year.c.status).where(m.fiscal_year.c.label == 2025)).scalar_one()
    assert status == "closed"


def test_stock_off_with_no_stock_items_cannot_check(books, owner):
    with books.begin() as conn:
        for name in ("warehouse", "manufacturing", "stock"):
            disable_plugin(conn, name)
    lock(books, date(2025, 12, 31))
    read = door.act(books, "run_year_end_checklist", {"year": 2025}, owner)
    assert _item(read, "stock") == {"name": "stock", "pass": False, "figure": "cannot check: stock is off"}
    refused = door.act(books, "close_year", {"year": 2025}, owner)
    assert refused["code"] == "stock_mismatch", refused
