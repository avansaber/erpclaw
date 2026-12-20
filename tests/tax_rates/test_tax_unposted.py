"""A deleted draft's tax rows go with the draft.

A taxed draft bill deleted with delete_draft_bill leaves no tax_line or
tax_line_tax row; then change_tax_rate active false passes. A raw DELETE of a
posted bill's tax rows is refused by the database, and the service refuses a
voucher with a posting. Deleting a draft works with the tax plugin off.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_purchases import tables as t

TODAY = "2026-11-17"
SUPPLIER = "City Power"
BILL_DATE = "2026-11-10"
DUE_DATE = "2026-12-10"


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Tax Delete Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        card = door.act(eng, "add_supplier", {"name": SUPPLIER}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        card = door.act(eng, "add_tax_rate", {"name": "INPUT6", "kind": "purchase", "rate": "6"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _record(eng, owner, submit, taxes=None):
    lines = [{"account": "Electricity", "amount": "250.00"}]
    if taxes:
        lines[0]["taxes"] = taxes
    card = door.act(eng, "record_bill", {
        "supplier": SUPPLIER, "lines": lines,
        "date": BILL_DATE, "due_date": DUE_DATE, "submit": submit}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted["data"]["number"]


def _tax_counts(eng, voucher_id):
    from erpclaw_core.db import metadata

    line, link = metadata.tables["tax_line"], metadata.tables["tax_line_tax"]
    with eng.connect() as conn:
        lines = conn.execute(select(line.c.id).where(
            line.c.voucher_type == "supplier_bill",
            line.c.voucher_id == voucher_id)).scalars().all()
        links = conn.execute(select(link.c.id)).scalars().all()
    return lines, links


def _bill_id(eng, number):
    with eng.connect() as conn:
        return conn.execute(select(t.purchase_bill.c.id).where(
            t.purchase_bill.c.number == number)).scalar_one()


def test_delete_taxed_draft_removes_tax_rows_and_frees_tax(books):
    eng, owner = books
    number = _record(eng, owner, submit=False, taxes=["INPUT6"])
    voucher_id = _bill_id(eng, number)
    lines, links = _tax_counts(eng, voucher_id)
    assert len(lines) == 2 and len(links) == 1, (lines, links)
    card = door.act(eng, "delete_draft_bill", {"bill": number}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    lines, links = _tax_counts(eng, voucher_id)
    assert lines == [] and links == []
    card = door.act(eng, "change_tax_rate", {"tax": "INPUT6", "active": False}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted


@pytest.mark.postgres_only("database triggers")
def test_raw_delete_of_posted_tax_rows_is_refused(books):
    from erpclaw_core.db import metadata

    eng, owner = books
    number = _record(eng, owner, submit=True, taxes=["INPUT6"])
    voucher_id = _bill_id(eng, number)
    line = metadata.tables["tax_line"]
    link = metadata.tables["tax_line_tax"]
    with eng.connect() as conn:
        row = conn.execute(select(line.c.id).where(
            line.c.voucher_type == "supplier_bill",
            line.c.voucher_id == voucher_id)).first()
        assert row is not None
        link_row = conn.execute(select(link.c.id)).first()
        assert link_row is not None
    with pytest.raises(DBAPIError, match="DELETE refused"):
        with eng.begin() as conn:
            conn.execute(line.delete().where(
                line.c.voucher_type == "supplier_bill",
                line.c.voucher_id == voucher_id))
    with pytest.raises(DBAPIError, match="DELETE refused"):
        with eng.begin() as conn:
            conn.execute(link.delete())
    lines, links = _tax_counts(eng, voucher_id)
    assert len(lines) == 2 and len(links) == 1


def test_remove_unposted_refuses_posted_voucher(books):
    from erpclaw_tax.compute import RemoveUnpostedIn, remove_unposted_fn

    eng, owner = books
    number = _record(eng, owner, submit=True, taxes=["INPUT6"])
    voucher_id = _bill_id(eng, number)
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        with pytest.raises(Refusal) as exc:
            remove_unposted_fn(ctx, RemoveUnpostedIn(
                voucher_type="supplier_bill", voucher_id=voucher_id,
                voucher_line_ids=list(conn.execute(select(t.purchase_bill_line.c.id).where(
                    t.purchase_bill_line.c.company_id == ctx.company_id,
                    t.purchase_bill_line.c.bill_id == voucher_id)).scalars())))
        assert exc.value.code == "voucher_posted", exc.value.code
    lines, links = _tax_counts(eng, voucher_id)
    assert len(lines) == 2 and len(links) == 1


def test_delete_draft_works_with_tax_plugin_off(books):
    from erpclaw_core.plugins import disable_plugin

    eng, owner = books
    number = _record(eng, owner, submit=False)
    with eng.begin() as conn:
        disable_plugin(conn, "tax")
    card = door.act(eng, "delete_draft_bill", {"bill": number}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    with eng.connect() as conn:
        assert conn.execute(select(t.purchase_bill.c.id).where(
            t.purchase_bill.c.number == number)).first() is None
