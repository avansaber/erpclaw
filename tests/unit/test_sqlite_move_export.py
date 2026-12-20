"""Moving in and journal export run the same on a local file.

A good items file lands the same rows and prices. A file with a bad
amount refuses in the import words and stores nothing. Switching the
plugin off and on keeps its tables and rows. The journal export writes
the stored money text byte for byte. The cross-edition leg plays the
same story on file books and server books and compares the landed
rows, the refusal words and the exported bytes.

Money stays Decimal. A float never appears.
"""
from __future__ import annotations

import os
import secrets
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from erpclaw_core import approvals, journal_export, ledger, uploads
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.db import make_engine, mark_demo
from erpclaw_core.journal_export import HEADER
from erpclaw_core.plugins import (REGISTRY, check_installed, disable_plugin, enable_plugin, enabled_plugins,
                                  load_plugins)
from erpclaw_core.setup import create_own_books, insert_standard_leaves, open_year

from erpclaw_move_in import tables as movein_tables

load_plugins()

CONTRACT_NAME = "import_movein_items"
COLUMN_MAP = {"Name": "item", "Price": "price"}
GOOD_FILE = "Name,Price\nWidget,10.00\nGadget,2.50\n"
BAD_FILE = "Name,Price\nWidget,not-an-amount\n"
BAD_WORDS = "Row 2: not-an-amount is not an amount."
POSTING_DAY = date(2026, 3, 5)
VOUCHER_ID = "11111111-1111-4111-8111-111111111111"
AMOUNT = Decimal("123456789012345.67")  # more digits than a float holds exactly


def file_url(path: Path) -> str:
    return "sqlite:///" + str(path)


def ready_books_on(engine) -> str:
    """One ready company, 2026 open, on books the engine already made."""
    cid = create_own_books(engine)
    mark_demo(engine)
    with engine.begin() as conn:
        insert_standard_leaves(conn, cid)
        open_year(conn, cid, 2026, 1)
        conn.execute(m.company.update().where(m.company.c.id == cid).values(
            name="Move Co", functional_currency="USD", fiscal_year_start_month=1,
            date_order="MDY", status="ready"))
    return cid


def ready_books(path: Path):
    """Fresh file books with one ready company. Returns (engine, company id)."""
    engine = make_engine(file_url(path), create=True)
    return engine, ready_books_on(engine)


def hold_csv(engine, name: str, text: str) -> None:
    """Hold file text under its name, as the person dropped it."""
    with engine.begin() as conn:
        uploads.hold(company_ctx(conn), "owner", name, text.encode("utf-8"))


def propose_items(engine, name: str):
    """The card for an items import of a held file."""
    contract = REGISTRY.contracts[CONTRACT_NAME]
    return approvals.propose(engine, contract, {
        "file": name, "source": "spreadsheet", "column_map": dict(COLUMN_MAP)})


def import_items(engine, name: str, text: str) -> None:
    """Hold one file and approve its card."""
    hold_csv(engine, name, text)
    outcome = propose_items(engine, name)
    approvals.approve(engine, outcome.approval_id, outcome.digest)


def stored_items(engine) -> list[tuple[str, Decimal, str]]:
    """Item names, prices and units, in name order."""
    with engine.connect() as conn:
        rows = conn.execute(select(m.item.c.name, m.item.c.standard_rate, m.item.c.unit)
                            .order_by(m.item.c.name)).all()
    return [(name, rate, unit) for name, rate, unit in rows]


def stored_batches(engine) -> list[tuple[str, int, list[tuple[int, str | None, str, str]]]]:
    """Each batch kind and count with its rows: line, old ref, local kind, label."""
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        found = list(conn.execute(select(movein_tables.batch).where(
            movein_tables.batch.c.company_id == ctx.company_id).order_by(
            movein_tables.batch.c.number)).mappings())
        out = []
        for row in found:
            lines = list(conn.execute(select(movein_tables.batch_row).where(
                movein_tables.batch_row.c.batch_id == row["id"]).order_by(
                movein_tables.batch_row.c.row_no)).mappings())
            out.append((row["kind"], row["row_count"],
                        [(line["row_no"], line["old_ref"], line["local_kind"], line["label"])
                         for line in lines]))
    return out


def post_one_journal(engine) -> None:
    """One balanced entry with a fixed voucher id, so two books can match."""
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        bank = ledger.account_by_number(ctx, "1100")["id"]
        sales = ledger.account_by_number(ctx, "4100")["id"]
        ledger.post(ctx, POSTING_DAY, "journal", VOUCHER_ID, [
            ledger.Line(bank, debit=AMOUNT),
            ledger.Line(sales, credit=AMOUNT),
        ])


def export_journal(engine, path: Path) -> bytes:
    """Export March 2026 and return the file's bytes."""
    with engine.begin() as conn:
        journal_export.export_journal(conn, path, from_date="2026-03-01", to_date="2026-03-31")
    return path.read_bytes()


def counts(engine) -> tuple[int, int, int]:
    """Item, batch and batch-row counts."""
    with engine.connect() as conn:
        items = conn.execute(select(m.item.c.id)).scalars().all()
        batches = conn.execute(select(movein_tables.batch.c.id)).scalars().all()
        lines = conn.execute(select(movein_tables.batch_row.c.id)).scalars().all()
    return len(items), len(batches), len(lines)


def test_good_items_import_lands_rows_and_prices(tmp_path):
    """A good file lands its items at exact prices and one batch."""
    engine, _cid = ready_books(tmp_path / "books.db")
    try:
        import_items(engine, "items.csv", GOOD_FILE)
        items = stored_items(engine)
        assert items == [("Gadget", Decimal("2.50"), "each"),
                         ("Widget", Decimal("10.00"), "each")]
        assert all(isinstance(rate, Decimal) for _name, rate, _unit in items)
        assert stored_batches(engine) == [
            ("items", 2, [(2, None, "item", "Widget"), (3, None, "item", "Gadget")])]
    finally:
        engine.dispose()


def test_bad_amount_refuses_in_import_words_and_stores_nothing(tmp_path):
    """A bad amount refuses with the row words. Nothing is stored."""
    engine, _cid = ready_books(tmp_path / "books.db")
    try:
        import_items(engine, "items.csv", GOOD_FILE)
        before = counts(engine)
        hold_csv(engine, "bad-items.csv", BAD_FILE)
        with pytest.raises(Refusal) as caught:
            propose_items(engine, "bad-items.csv")
        assert caught.value.code == "import_row"
        assert str(caught.value) == BAD_WORDS
        assert counts(engine) == before
    finally:
        engine.dispose()


def test_switch_off_and_on_keeps_tables_and_rows(tmp_path):
    """Off keeps the tables and the landed rows. On brings the plugin back."""
    engine, _cid = ready_books(tmp_path / "books.db")
    try:
        import_items(engine, "items.csv", GOOD_FILE)
        before_batches = stored_batches(engine)
        before_items = stored_items(engine)

        with engine.begin() as conn:
            disable_plugin(conn, "move_in")
        with engine.connect() as conn:
            assert "move_in" not in enabled_plugins(conn)
            present = set(inspect(conn).get_table_names())
        assert {"movein_batch", "movein_row", "movein_signoff"} <= present
        check_installed(engine)  # switched-off books still open
        assert stored_batches(engine) == before_batches

        with engine.begin() as conn:
            enable_plugin(conn, "move_in")
        with engine.connect() as conn:
            assert "move_in" in enabled_plugins(conn)
        assert stored_items(engine) == before_items
        import_items(engine, "more-items.csv", "Name,Price\nSprocket,4.25\n")
        assert ("Sprocket", Decimal("4.25"), "each") in stored_items(engine)
    finally:
        engine.dispose()


def test_journal_export_writes_stored_money_text(tmp_path):
    """The export holds the exact stored text, header first, byte for byte."""
    engine, _cid = ready_books(tmp_path / "books.db")
    try:
        post_one_journal(engine)
        first = export_journal(engine, tmp_path / "journal-a.csv")
        second = export_journal(engine, tmp_path / "journal-b.csv")
        assert first == second
        lines = first.decode("utf-8").splitlines()
        assert lines[0] == ",".join(HEADER)
        assert "123456789012345.67" in lines[1]
        header = lines[0].split(",")
        cells = dict(zip(header, lines[1].split(",")))
        assert cells["debit"] == "123456789012345.67"
        assert cells["credit"] == "0.00"
        assert cells["functional_debit"] == "123456789012345.67"
        assert cells["functional_credit"] == "0.00"
        assert cells["voucher_id"] == VOUCHER_ID
    finally:
        engine.dispose()


def pg_admin_or_skip():
    """The server admin address, or a skip when no server answers."""
    url = make_url(os.environ["ERPCLAW_PG_TEST_URL"])
    admin = url.set(database="postgres")
    probe = create_engine(admin, poolclass=NullPool, hide_parameters=True)
    try:
        with probe.connect() as conn:
            conn.exec_driver_sql("SELECT 1")
    except Exception:
        pytest.skip("no PostgreSQL server answers")
    finally:
        probe.dispose()
    return admin


@pytest.fixture
def pg_databases():
    """Fresh server databases for the cross-edition leg, dropped at the end."""
    admin = pg_admin_or_skip()
    made: list[str] = []

    def fresh() -> str:
        maker = create_engine(admin, poolclass=NullPool, isolation_level="AUTOCOMMIT",
                              hide_parameters=True)
        try:
            with maker.connect() as conn:
                name = f"move_export_{secrets.token_hex(4)}_test"
                conn.exec_driver_sql(f'CREATE DATABASE "{name}"')
                made.append(name)
                return admin.set(database=name).render_as_string(hide_password=False)
        finally:
            maker.dispose()

    yield fresh
    dropper = create_engine(admin, poolclass=NullPool, isolation_level="AUTOCOMMIT",
                            hide_parameters=True)
    try:
        with dropper.connect() as conn:
            for name in made:
                conn.exec_driver_sql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    finally:
        dropper.dispose()


def play_the_story(engine) -> tuple[list, list, str, str]:
    """Good import, bad import, one posting. Returns items, batches, refusal, code."""
    import_items(engine, "items.csv", GOOD_FILE)
    hold_csv(engine, "bad-items.csv", BAD_FILE)
    try:
        propose_items(engine, "bad-items.csv")
    except Refusal as exc:
        refusal, code = str(exc), exc.code
    else:  # the bad file must refuse
        raise AssertionError("the bad amount file was not refused")
    post_one_journal(engine)
    return stored_items(engine), stored_batches(engine), refusal, code


@pytest.mark.postgres_only("the same story on server books needs a PostgreSQL server")
def test_same_story_same_rows_words_and_export_bytes(tmp_path, pg_databases):
    """File books and server books land alike and export alike."""
    file_engine, _cid = ready_books(tmp_path / "books.db")
    server_engine = make_engine(pg_databases())
    try:
        ready_books_on(server_engine)
        file_items, file_batches, file_refusal, file_code = play_the_story(file_engine)
        server_items, server_batches, server_refusal, server_code = play_the_story(server_engine)
        assert file_items == server_items
        assert file_batches == server_batches
        assert file_refusal == server_refusal == BAD_WORDS
        assert file_code == server_code == "import_row"
        file_bytes = export_journal(file_engine, tmp_path / "file-journal.csv")
        server_bytes = export_journal(server_engine, tmp_path / "server-journal.csv")
        assert file_bytes == server_bytes
    finally:
        file_engine.dispose()
        server_engine.dispose()
