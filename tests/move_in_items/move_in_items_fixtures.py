"""Fresh books and held spreadsheet files for the item import tests.

Each test gets new books with one company, the move-in contract switched on,
and the file read from the hold like the chat path reads it.
"""
from __future__ import annotations

from contextlib import contextmanager

from sqlalchemy import select

from erpclaw_core import db, door, setup
from erpclaw_core import models as m
from move_in_support import hold_csv as _hold_csv
from move_in_support import hold_pdf as _hold_pdf
from move_in_support import plant_batch, plant_signoff

ITEMS_FILE = "opening-items.csv"
ITEMS_CSV = ("Item,Price,Unit,Kind,Valuation,Warehouse,Old ID\n"
             "Copper Wire,28.00,each,stock,fifo,Main Warehouse,I-001\n"
             "Fitting Service,90.00,hour,service,,,I-002\n"
             "Motor Housing Unit,120.00,each,stock,moving_average,Main Warehouse,I-003\n")
ITEM_MAP = {"Item": "item", "Price": "price", "Unit": "unit", "Kind": "kind", "Valuation": "valuation",
            "Warehouse": "warehouse", "Old ID": "old_id"}

__all__ = ["ITEMS_FILE", "ITEMS_CSV", "ITEM_MAP", "hold_csv", "hold_pdf", "plant_batch", "plant_signoff",
           "company_id", "play", "refuse", "fresh_books", "item_fields", "card_lines"]


def hold_csv(engine, person, name, data):
    """Hold text or bytes as a CSV file through the shared hold helper."""
    raw = data.encode("utf-8") if isinstance(data, str) else bytes(data)
    return _hold_csv(engine, person, name, raw)


def hold_pdf(engine, person, name, data=b"%PDF-1.4\nmove-in test\n"):
    """Hold bytes as a PDF file through the shared hold helper."""
    raw = data.encode("utf-8") if isinstance(data, str) else bytes(data)
    return _hold_pdf(engine, person, name, raw)


def company_id(engine) -> str:
    with engine.connect() as conn:
        return conn.execute(select(m.company.c.id)).scalar_one()


def play(engine, owner, action, fields, monkeypatch=None, day="2026-02-15"):
    """One approved card on the given business day; the tests fail otherwise."""
    if monkeypatch is not None:
        monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(engine, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def refuse(engine, owner, action, fields):
    refused = door.act(engine, action, dict(fields), owner)
    assert refused["kind"] == "refusal", refused
    return refused


@contextmanager
def fresh_books(monkeypatch):
    """New books with one company, the move-in contract on, and the move-in tables made."""
    from conftest import drop_everything, empty_books

    from erpclaw_move_in import tables as movein_tables

    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        play(eng, owner, "set_up_company",
             {"name": "Harborlight Trading", "currency": "USD", "fiscal_year_start_month": 1,
              "date_order": "MDY", "time_zone": "UTC", "books_start": "2026-01-01"},
             monkeypatch, "2026-01-01")
        monkeypatch.setenv("ERPCLAW_TODAY", "2026-02-15")
        with eng.begin() as conn:
            movein_tables.batch.create(conn, checkfirst=True)
            movein_tables.batch_row.create(conn, checkfirst=True)
            movein_tables.signoff.create(conn, checkfirst=True)
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def item_fields(name=ITEMS_FILE, column_map=None, source="spreadsheet"):
    return {"file": name, "source": source, "column_map": dict(ITEM_MAP if column_map is None else column_map)}


def card_lines(card):
    return [(row["label"], row["value"]) for row in card["rows"]]
