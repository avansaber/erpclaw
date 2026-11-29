"""A cancelled draft invoice's tax rows go with the cancel.

A taxed draft invoice stores its tax rows, and cancel_invoice of a draft
used to leave them, so change_tax_rate active false was refused for ever.
The draft cancel now calls tax.remove_unposted for the invoice in the same
transaction when the tax plugin is on; a posted invoice's cancel is as
today and keeps its rows.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_sales import tables as st

TODAY = "2026-11-15"
CUSTOMER = "Bright Dental"
ITEM = "Cleaning"


def _play(eng, owner, action, fields, monkeypatch, day=TODAY):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


@pytest.fixture
def books(monkeypatch):
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _play(eng, owner, "set_up_company",
              {"name": "Harbor Dental Supply", "currency": "USD",
               "fiscal_year_start_month": 1, "date_order": "MDY",
               "time_zone": "UTC", "books_start": "2025-01-01"},
              monkeypatch, "2025-01-01")
        _play(eng, owner, "add_customer", {"name": CUSTOMER}, monkeypatch, "2025-01-01")
        _play(eng, owner, "add_item",
              {"name": ITEM, "price": "90.00", "unit": "each", "kind": "service"},
              monkeypatch, "2025-01-01")
        _play(eng, owner, "add_tax_rate", {"name": "VAT", "kind": "sale", "rate": "20"},
              monkeypatch, "2025-01-01")
        monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _invoice_id(eng, number):
    with eng.connect() as conn:
        return conn.execute(select(st.invoice.c.id).where(
            st.invoice.c.number == number)).scalar_one()


def _tax_counts(eng, voucher_id):
    from erpclaw_core.db import metadata

    line, link = metadata.tables["tax_line"], metadata.tables["tax_line_tax"]
    with eng.connect() as conn:
        lines = conn.execute(select(line.c.id).where(
            line.c.voucher_type == "sales_invoice",
            line.c.voucher_id == voucher_id)).scalars().all()
        line_ids = set(conn.execute(select(st.invoice_line.c.id).where(
            st.invoice_line.c.invoice_id == voucher_id)).scalars().all())
        links = conn.execute(select(link.c.id).where(
            link.c.owner_type == "sales_invoice_line",
            link.c.owner_line_id.in_(sorted(line_ids)) if line_ids else False)).scalars().all() \
            if line_ids else []
    return lines, links


def test_cancelled_draft_invoice_leaves_no_tax_rows_and_frees_tax(books, monkeypatch):
    eng, owner = books
    _, posted = _play(eng, owner, "create_invoice", {
        "customer": CUSTOMER,
        "items": [{"item": ITEM, "quantity": "1", "taxes": ["VAT"]}],
        "submit": False}, monkeypatch)
    number = posted["data"]["number"]
    voucher_id = _invoice_id(eng, number)
    lines, links = _tax_counts(eng, voucher_id)
    assert len(lines) == 2 and len(links) == 1, (lines, links)
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    refused = door.act(eng, "change_tax_rate", {"tax": "VAT", "active": False}, owner)
    assert refused["kind"] == "refusal" and refused["code"] == "tax_in_use", refused
    _play(eng, owner, "cancel_invoice", {"invoice": number}, monkeypatch)
    lines, links = _tax_counts(eng, voucher_id)
    assert lines == [] and links == [], (lines, links)
    with eng.connect() as conn:
        status = conn.execute(select(st.invoice.c.status).where(
            st.invoice.c.id == voucher_id)).scalar_one()
        assert status == "cancelled"
    _, changed = _play(eng, owner, "change_tax_rate", {"tax": "VAT", "active": False}, monkeypatch)
    assert changed["kind"] == "posted", changed


def test_posted_invoice_cancel_keeps_its_tax_rows(books, monkeypatch):
    eng, owner = books
    _, posted = _play(eng, owner, "create_invoice", {
        "customer": CUSTOMER,
        "items": [{"item": ITEM, "quantity": "1", "taxes": ["VAT"]}]}, monkeypatch)
    number = posted["data"]["number"]
    voucher_id = _invoice_id(eng, number)
    lines, links = _tax_counts(eng, voucher_id)
    assert len(lines) == 2 and len(links) == 1, (lines, links)
    _play(eng, owner, "cancel_invoice", {"invoice": number}, monkeypatch)
    after_lines, after_links = _tax_counts(eng, voucher_id)
    assert len(after_lines) == 2 and len(after_links) == 1, (after_lines, after_links)
    with eng.connect() as conn:
        status = conn.execute(select(st.invoice.c.status).where(
            st.invoice.c.id == voucher_id)).scalar_one()
        assert status == "cancelled"
    _, changed = _play(eng, owner, "change_tax_rate", {"tax": "VAT", "active": False}, monkeypatch)
    assert changed["kind"] == "posted", changed


def test_cancel_draft_works_with_tax_plugin_off(books, monkeypatch):
    from erpclaw_core.plugins import disable_plugin

    eng, owner = books
    _, posted = _play(eng, owner, "create_invoice", {
        "customer": CUSTOMER,
        "items": [{"item": ITEM, "quantity": "1"}],
        "submit": False}, monkeypatch)
    number = posted["data"]["number"]
    with eng.begin() as conn:
        disable_plugin(conn, "tax")
    _play(eng, owner, "cancel_invoice", {"invoice": number}, monkeypatch)
    with eng.connect() as conn:
        status = conn.execute(select(st.invoice.c.status).where(
            st.invoice.c.number == number)).scalar_one()
        assert status == "cancelled"


def test_sales_declares_tax_remove_unposted_use():
    from erpclaw_sales import MANIFEST

    assert "tax.remove_unposted?" in MANIFEST.uses
