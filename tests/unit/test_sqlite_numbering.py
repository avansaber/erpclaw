"""Conflict inserts on SQLite, with PostgreSQL forms unchanged.

Number minting stays gapless through the real next_number. Each
returning site gives its id back on SQLite: barcode, default
bin, package and planning settings. The default bin commit runs only
inside an approved card, so its proof runs the site's own insert
statement. Money stays Decimal. A float never appears.
"""
from __future__ import annotations

import threading
import time
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import dialect, ledger, numbering
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx, new_id, now
from erpclaw_core.db import make_engine
from erpclaw_core.setup import create_own_books, insert_standard_leaves, open_year
from erpclaw_manufacturing import tables as mt
from erpclaw_manufacturing.contracts.planning import PlanningSettings, commit_settings
from erpclaw_stock import tables as st
from erpclaw_stock.barcodes import AddBarcode, commit_add_barcode
from erpclaw_warehouse import tables as wt
from erpclaw_warehouse.packing import PackLine, PackPick, commit_pack_pick

DAY = date(2026, 3, 5)


def file_url(tmp_path, name="books.db"):
    return "sqlite:///" + str(tmp_path / name)


def ready_books(tmp_path, name="books.db"):
    """Fresh SQLite books, one ready company, 2026 open. Plugin tables
    stand, as create_own_books records every plugin. Returns (engine, url, cid)."""
    url = file_url(tmp_path, name)
    engine = make_engine(url, create=True)
    cid = create_own_books(engine)
    with engine.begin() as conn:
        insert_standard_leaves(conn, cid)
        open_year(conn, cid, 2026, 1)
        conn.execute(m.company.update().where(m.company.c.id == cid).values(
            name="Test Co", functional_currency="USD", fiscal_year_start_month=1,
            date_order="MDY", status="ready"))
    return engine, url, cid


def stock_rows(conn, cid):
    """One stock item, one warehouse and one bin, by direct rows.
    Returns (item_id, warehouse_id, bin_id)."""
    ctx = company_ctx(conn, business_date=DAY)
    item_id, warehouse_id, bin_id = new_id(), new_id(), new_id()
    account_id = ledger.account_by_number(ctx, "1100")["id"]
    conn.execute(m.item.insert().values(
        id=item_id, company_id=cid, name="Widget", unit="each",
        standard_rate=Decimal("10"), kind="stock", status="active"))
    conn.execute(st.stock_item.insert().values(
        id=new_id(), company_id=cid, item_id=item_id, method="fifo", created_at=now()))
    conn.execute(st.warehouse.insert().values(
        id=warehouse_id, company_id=cid, name="Main", account_id=account_id,
        is_default=False, position=1, created_at=now()))
    conn.execute(st.bin.insert().values(
        id=bin_id, company_id=cid, warehouse_id=warehouse_id, code="A1",
        kind="bin", active=True, created_at=now()))
    return item_id, warehouse_id, bin_id


def test_next_number_gapless_on_sqlite(tmp_path):
    """Two mints give 1 then 2. One series row stands, holding 3."""
    engine, _url, cid = ready_books(tmp_path)
    try:
        with engine.begin() as conn:
            ctx = company_ctx(conn, business_date=DAY)
            first = numbering.next_number(ctx, "JE", DAY)
            second = numbering.next_number(ctx, "JE", DAY)
        assert (first, second) == ("JE-2026-00001", "JE-2026-00002")
        with engine.begin() as conn:
            rows = conn.execute(select(m.number_series.c.next_value).where(
                m.number_series.c.company_id == cid,
                m.number_series.c.series == "JE")).scalars().all()
        assert rows == [3]
    finally:
        engine.dispose()


def test_interleaved_next_number_stays_gapless(tmp_path):
    """With the real next_number: two writers interleave.

    The first holds its write open after minting. The second waits on
    the file lock, then mints. No number repeats.
    """
    engine, url, cid = ready_books(tmp_path)
    held = threading.Event()
    release = threading.Event()
    results = {}

    def writer(name, hold):
        other = make_engine(url)
        try:
            with other.begin() as conn:
                ctx = company_ctx(conn, business_date=DAY)
                results[name] = numbering.next_number(ctx, "JE", DAY)
                if hold:
                    held.set()
                    release.wait(20)
        except BaseException as exc:  # surfaced in the main thread below
            results[name + "_error"] = exc
            held.set()
        finally:
            other.dispose()

    first = threading.Thread(target=writer, args=("first", True), name="first-writer")
    second = threading.Thread(target=writer, args=("second", False), name="second-writer")
    first.start()
    assert held.wait(20), "first writer never took the write lock"
    second.start()
    time.sleep(0.7)
    assert "second" not in results and "second_error" not in results  # still waiting on the lock
    release.set()
    first.join(20)
    second.join(20)
    engine.dispose()
    assert results == {"first": "JE-2026-00001", "second": "JE-2026-00002"}


def test_returning_barcode_insert_gives_row_on_sqlite(tmp_path):
    """The barcode commit lands its row through returning."""
    engine, _url, cid = ready_books(tmp_path)
    try:
        with engine.begin() as conn:
            item_id, _warehouse_id, _bin_id = stock_rows(conn, cid)
        with engine.begin() as conn:
            ctx = company_ctx(conn, business_date=DAY)
            result = commit_add_barcode(
                ctx, AddBarcode(code="WIDGET-001", item="Widget"), "barcode-1")
        assert result.data == {"code": "WIDGET-001", "item": "Widget"}
        with engine.begin() as conn:
            row = conn.execute(select(st.barcode).where(
                st.barcode.c.company_id == cid,
                st.barcode.c.code == "WIDGET-001")).mappings().one()
        assert row["item_id"] == item_id and row["id"]
    finally:
        engine.dispose()


def test_returning_default_bin_insert_gives_id_on_sqlite(tmp_path):
    """The default bin site statement returns its id.

    The commit itself runs only inside an approved card, so this runs
    the site's insert exactly as the site builds it. A second default
    for the same pair returns no id, as the site expects.
    """
    engine, _url, cid = ready_books(tmp_path)
    try:
        with engine.begin() as conn:
            item_id, warehouse_id, bin_id = stock_rows(conn, cid)
            ctx = company_ctx(conn, business_date=DAY)
            table = st.default_bin
            row_id = new_id()
            returned = conn.execute(dialect.insert_on_conflict_do_nothing(ctx, table).values(
                id=row_id, company_id=cid, item_id=item_id, warehouse_id=warehouse_id,
                bin_id=bin_id, created_at=now()).returning(table.c.id)).scalar_one_or_none()
            assert returned == row_id
            again = conn.execute(dialect.insert_on_conflict_do_nothing(ctx, table).values(
                id=new_id(), company_id=cid, item_id=item_id, warehouse_id=warehouse_id,
                bin_id=bin_id, created_at=now()).returning(table.c.id)).scalar_one_or_none()
            assert again is None
            count = conn.execute(select(table).where(
                table.c.company_id == cid)).scalars().all()
        assert len(count) == 1
    finally:
        engine.dispose()


def test_returning_package_insert_gives_row_on_sqlite(tmp_path):
    """The packing commit lands its package through returning.

    A second pack with the same barcode refuses, as the site expects.
    """
    engine, _url, cid = ready_books(tmp_path)
    try:
        with engine.begin() as conn:
            item_id, warehouse_id, _bin_id = stock_rows(conn, cid)
            pick_id = new_id()
            conn.execute(wt.pick.insert().values(
                id=pick_id, company_id=cid, number="PK-2026-00001", order_id=new_id(),
                order_number="SO-1", warehouse_id=warehouse_id, status="picked",
                created_by="owner", created_at=now()))
            conn.execute(wt.pick_line.insert().values(
                id=new_id(), company_id=cid, pick_id=pick_id, line_no=1,
                order_line_id=new_id(), item_id=item_id, to_pick="5", picked="5"))
        with engine.begin() as conn:
            ctx = company_ctx(conn, business_date=DAY)
            result = commit_pack_pick(ctx, PackPick(
                pick="PK-2026-00001",
                lines=[PackLine(item="Widget", quantity=Decimal("2"))],
                barcode="BOX-1", close=True), "pack-1")
        assert result.data == {"number": "PKG-2026-00001"}
        with engine.begin() as conn:
            row = conn.execute(select(wt.package).where(
                wt.package.c.company_id == cid,
                wt.package.c.barcode == "BOX-1")).mappings().one()
        assert row["number"] == "PKG-2026-00001" and row["id"]
        with pytest.raises(Refusal) as caught:
            with engine.begin() as conn:
                ctx = company_ctx(conn, business_date=DAY)
                commit_pack_pick(ctx, PackPick(
                    pick="PK-2026-00001",
                    lines=[PackLine(item="Widget", quantity=Decimal("1"))],
                    barcode="BOX-1"), "pack-2")
        assert caught.value.code == "barcode_exists"
    finally:
        engine.dispose()


def test_returning_planning_settings_insert_gives_row_on_sqlite(tmp_path):
    """Planning settings insert once, then update in place."""
    engine, _url, cid = ready_books(tmp_path)
    try:
        with engine.begin() as conn:
            ctx = company_ctx(conn, business_date=DAY)
            commit_settings(ctx, PlanningSettings(lead_days=2, horizon_days=30), "settings-1")
        with engine.begin() as conn:
            ctx = company_ctx(conn, business_date=DAY)
            commit_settings(ctx, PlanningSettings(lead_days=3, horizon_days=60), "settings-2")
            rows = conn.execute(select(mt.planning_settings).where(
                mt.planning_settings.c.company_id == cid)).mappings().all()
        assert len(rows) == 1
        assert rows[0]["lead_days"] == 3 and rows[0]["horizon_days"] == 60
    finally:
        engine.dispose()
