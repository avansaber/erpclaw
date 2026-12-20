"""The two tax delete triggers lock the document.

tax_0005 redefines both trigger functions so that a DELETE locks its
document row FOR SHARE and requires a draft, as purchases_0003 does for a
draft's lines. Two transactions, one submitting a draft bill and one
deleting its tax rows: the delete waits for the lock and is then refused,
or the submit sees the rows; never a posted voucher without its tax rows.
"""
from __future__ import annotations

import importlib.util
import threading
import time
from pathlib import Path

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_purchases import tables as t
from erpclaw_tax import compute

from test_approvals_concurrency import a_session_waits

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
            "name": "Tax Lock Co", "currency": "USD",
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


def _bill_id(eng, number):
    with eng.connect() as conn:
        return conn.execute(select(t.purchase_bill.c.id).where(
            t.purchase_bill.c.number == number)).scalar_one()


def _tax_counts(eng, voucher_id):
    from erpclaw_core.db import metadata

    line, link = metadata.tables["tax_line"], metadata.tables["tax_line_tax"]
    with eng.connect() as conn:
        lines = conn.execute(select(line.c.id).where(
            line.c.voucher_type == "supplier_bill",
            line.c.voucher_id == voucher_id)).scalars().all()
        links = conn.execute(select(link.c.id)).scalars().all()
    return lines, links


def test_tax_0005_is_present_after_tax_0004():
    versions = Path(compute.__file__).parent / "migrations/versions"
    assert (versions / "tax_0005_lock_drafts.py").exists()
    assert (versions / "tax_0004_foreign_rows.py").exists()
    spec = importlib.util.spec_from_file_location(
        "tax_0005_check", versions / "tax_0005_lock_drafts.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.revision == "tax_0005"
    assert module.down_revision == "tax_0004"


def _hold_bill_for_update(eng, bill_id):
    holder = eng.connect()
    txn = holder.begin()
    holder.execute(select(t.purchase_bill).where(
        t.purchase_bill.c.id == bill_id).with_for_update())
    return holder, txn


def _run_delete(eng, sql, params, box, key):
    def body():
        try:
            with eng.begin() as conn:
                conn.execute(text(sql), params)
            box[key] = "deleted"
        except Exception as exc:  # noqa: BLE001 - asserted by the test
            box[key] = exc

    th = threading.Thread(target=body, daemon=True)
    th.start()
    return th


@pytest.mark.postgres_only(reason="row locks")
def test_tax_line_delete_waits_for_bill_lock_and_is_refused(books):
    eng, owner = books
    number = _record(eng, owner, submit=False, taxes=["INPUT6"])
    voucher_id = _bill_id(eng, number)
    lines, links = _tax_counts(eng, voucher_id)
    assert len(lines) == 2 and len(links) == 1, (lines, links)
    holder, txn = _hold_bill_for_update(eng, voucher_id)
    try:
        box: dict = {}
        th = _run_delete(eng, "DELETE FROM tax_line WHERE voucher_type = 'supplier_bill' AND voucher_id = :vid",
                         {"vid": voucher_id}, box, "delete")
        assert a_session_waits(eng), "the tax delete never waited for the bill lock"
        holder.execute(t.purchase_bill.update().where(
            t.purchase_bill.c.id == voucher_id).values(status="submitted"))
        txn.commit()
        th.join(timeout=30)
        assert not th.is_alive(), "the tax delete is stuck"
        result = box["delete"]
        assert isinstance(result, DBAPIError), result
        assert "DELETE refused" in str(result.orig), result
        lines, links = _tax_counts(eng, voucher_id)
        assert len(lines) == 2 and len(links) == 1, (lines, links)
        with eng.connect() as conn:
            status = conn.execute(select(t.purchase_bill.c.status).where(
                t.purchase_bill.c.id == voucher_id)).scalar_one()
            assert status == "submitted"
    finally:
        if txn.is_active:
            txn.rollback()
        holder.close()


@pytest.mark.postgres_only(reason="row locks")
def test_tax_line_tax_delete_waits_for_bill_lock_and_is_refused(books):
    eng, owner = books
    number = _record(eng, owner, submit=False, taxes=["INPUT6"])
    voucher_id = _bill_id(eng, number)
    lines, links = _tax_counts(eng, voucher_id)
    assert len(lines) == 2 and len(links) == 1, (lines, links)
    holder, txn = _hold_bill_for_update(eng, voucher_id)
    try:
        box: dict = {}
        th = _run_delete(eng, "DELETE FROM tax_line_tax", {}, box, "delete")
        assert a_session_waits(eng), "the tax link delete never waited for the bill lock"
        holder.execute(t.purchase_bill.update().where(
            t.purchase_bill.c.id == voucher_id).values(status="submitted"))
        txn.commit()
        th.join(timeout=30)
        assert not th.is_alive(), "the tax link delete is stuck"
        result = box["delete"]
        assert isinstance(result, DBAPIError), result
        assert "DELETE refused" in str(result.orig), result
        lines, links = _tax_counts(eng, voucher_id)
        assert len(lines) == 2 and len(links) == 1, (lines, links)
    finally:
        if txn.is_active:
            txn.rollback()
        holder.close()


@pytest.mark.postgres_only(reason="row locks")
def test_delete_after_aborted_submit_still_goes_through(books):
    eng, owner = books
    number = _record(eng, owner, submit=False, taxes=["INPUT6"])
    voucher_id = _bill_id(eng, number)
    holder, txn = _hold_bill_for_update(eng, voucher_id)
    try:
        box: dict = {}
        th = _run_delete(eng, "DELETE FROM tax_line WHERE voucher_type = 'supplier_bill' AND voucher_id = :vid",
                         {"vid": voucher_id}, box, "delete")
        assert a_session_waits(eng), "the tax delete never waited for the bill lock"
        txn.rollback()
        th.join(timeout=30)
        assert not th.is_alive(), "the tax delete is stuck"
        assert box["delete"] == "deleted", box["delete"]
        lines, _ = _tax_counts(eng, voucher_id)
        assert lines == []
    finally:
        if txn.is_active:
            txn.rollback()
        holder.close()
        time.sleep(0.05)
