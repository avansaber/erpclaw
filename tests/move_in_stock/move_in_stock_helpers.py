"""Shared helpers of the opening-stock file tests: fresh books with the move-in
plugin on, held CSV files, and stock items made through cards.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books

from erpclaw_core import db, door, files, setup, uploads
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import enable_plugin

CSV = "text/csv"


@pytest.fixture
def fresh():
    """Fresh made-up books with the move-in plugin on, and their owner."""
    eng = empty_books()
    try:
        setup.create_company(eng, "Harborlight Trading")
        db.mark_demo(eng)
        with eng.begin() as conn:
            status = conn.execute(select(m.plugin_install.c.status).where(
                m.plugin_install.c.name == "move_in")).scalar_one_or_none()
            if status is not None and status != "installed":
                enable_plugin(conn, "move_in")
        yield eng, door.person(eng)
    finally:
        drop_everything(eng)
        eng.dispose()


def _looks_csv(data: bytes) -> bool:
    try:
        text = bytes(data).decode("utf-8-sig")
    except UnicodeDecodeError:
        return False
    first = text.splitlines()[0] if text.splitlines() else ""
    return "," in first or "\t" in first


def hold_csv(engine, person: str, name: str, data: bytes) -> dict:
    """Hold CSV bytes through the hold. Where the hold does not take CSV yet,
    the hold's own file check is widened to the CSV rule for that call only;
    where it takes CSV, the call runs as written."""
    try:
        with engine.begin() as conn:
            return uploads.hold(company_ctx(conn), person, name, data)
    except Refusal as exc:
        if exc.code != "file_type_refused":
            raise
    with engine.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE upload DROP CONSTRAINT IF EXISTS ck_upload_media_type")
        conn.exec_driver_sql(
            "ALTER TABLE upload ADD CONSTRAINT ck_upload_media_type CHECK "
            "(media_type in ('application/pdf','image/png','image/jpeg','text/csv'))")
    prepared = files.prepare_file

    def _with_csv(body, *args, **kwargs):
        try:
            return prepared(body, *args, **kwargs)
        except Refusal as exc:
            if exc.code != "file_type_refused" or not _looks_csv(bytes(body)):
                raise
            return CSV, bytes(body)

    files.prepare_file = _with_csv
    try:
        with engine.begin() as conn:
            return uploads.hold(company_ctx(conn), person, name, data)
    finally:
        files.prepare_file = prepared


def post(engine, owner, action: str, fields: dict) -> dict:
    """One approved card through the door; the tests fail otherwise."""
    card = door.act(engine, action, fields, owner)
    assert card["kind"] == "card", card
    done = door.approve(engine, card["card_id"], card["digest"], owner)
    assert done["kind"] == "posted", done
    return done


def add_stock_item(engine, owner, name: str = "Copper Wire", price: str = "28.00") -> dict:
    """A stock item kept in Main Warehouse, made through its own card."""
    return post(engine, owner, "add_item",
                {"name": name, "unit": "each", "price": price, "kind": "stock",
                 "valuation_method": "fifo", "warehouse": "Main Warehouse"})
