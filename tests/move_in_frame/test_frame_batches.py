"""The batch record: numbers under the lock, the dedup across kinds, the
sign-off read and the stored totals."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core.common import Refusal, company_ctx, new_id, now

from erpclaw_move_in import batches

from move_in_frame_helpers import hold_csv, movein_tables

PERSON = "owner"
DATA_A = b"Customer,Email,City,Old ID\nAcme,a@x,Austin,C-1\nHooli,h@x,,C-2\n"
DATA_B = b"Supplier,Email\nInitech,i@x\n"


def _held(engine, name="buyers.csv", data=DATA_A):
    return hold_csv(engine, PERSON, name, data)


def _record(engine, tables, held, kind="customers", rows=None, **totals):
    if rows is None:
        rows = [{"row_no": 2, "old_ref": "C-1", "local_kind": "customer", "label": "Acme"},
                {"row_no": 3, "old_ref": "C-2", "local_kind": "customer", "label": "Hooli"}]
    with engine.begin() as conn:
        return batches.record(company_ctx(conn), kind, held, "spreadsheet",
                              {"Customer": "customer"}, rows, **totals)


def test_first_batch_is_number_1_with_its_rows(engine):
    tables = movein_tables(engine)
    held = _held(engine)
    assert _record(engine, tables, held) == 1
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        batch = conn.execute(select(tables.batch).where(
            tables.batch.c.company_id == ctx.company_id)).mappings().one()
        assert (batch["number"], batch["kind"], batch["file_name"]) == (1, "customers", "buyers.csv")
        assert batch["file_sha256"] == held["sha256"]
        assert (batch["source"], batch["column_map"]) == ("spreadsheet", '{"Customer": "customer"}')
        assert (batch["row_count"], batch["object_count"]) == (2, 2)
        assert (batch["total"], batch["state"]) == (None, "committed")
        assert batch["batch_date"] == ctx.today
        assert batch["created_by"] == PERSON
        entries = list(conn.execute(select(tables.batch_row).where(
            tables.batch_row.c.batch_id == batch["id"]).order_by(
                tables.batch_row.c.row_no)).mappings())
        assert [(entry["row_no"], entry["old_ref"], entry["label"]) for entry in entries] == [
            (2, "C-1", "Acme"), (3, "C-2", "Hooli")]


def test_second_batch_is_number_2(engine):
    tables = movein_tables(engine)
    assert _record(engine, tables, _held(engine, "a.csv", DATA_A)) == 1
    assert _record(engine, tables, _held(engine, "b.csv", DATA_B), kind="suppliers",
                   rows=[{"row_no": 2, "old_ref": "V-1", "local_kind": "supplier",
                           "label": "Initech"}]) == 2


def test_same_bytes_refuse_as_the_first_batch(engine):
    tables = movein_tables(engine)
    held = _held(engine)
    _record(engine, tables, held)
    with engine.connect() as conn:
        with pytest.raises(Refusal) as caught:
            batches.check_new_file(company_ctx(conn), held)
    assert caught.value.code == "file_already_imported"
    assert str(caught.value) == "buyers.csv was already imported as batch 1."


def test_same_bytes_refuse_as_another_kind(engine):
    tables = movein_tables(engine)
    _record(engine, tables, _held(engine), kind="customers")
    held = _held(engine, "same.csv", DATA_A)
    with engine.connect() as conn:
        with pytest.raises(Refusal) as caught:
            batches.check_new_file(company_ctx(conn), held)
    assert caught.value.code == "file_already_imported"
    assert str(caught.value) == "same.csv was already imported as batch 1."


def test_new_bytes_pass_the_dedup(engine):
    tables = movein_tables(engine)
    _record(engine, tables, _held(engine, "a.csv", DATA_A))
    held = _held(engine, "b.csv", DATA_B)
    with engine.connect() as conn:
        batches.check_new_file(company_ctx(conn), held)


def test_totals_are_stored_as_plain_text(engine):
    tables = movein_tables(engine)
    held = _held(engine, "tb.csv", b"Account,Debit,Credit\n1100,200.00,\n")
    rows = [{"row_no": 2, "local_kind": "account", "label": "1100 Bank",
             "debit": Decimal("200.00"), "credit": Decimal("0.00"), "row_role": "posted"}]
    with engine.begin() as conn:
        number = batches.record(company_ctx(conn), "balances", held, "spreadsheet",
                                {"Account": "account"}, rows, debit=Decimal("200.00"),
                                credit="0.00", plug="200.00", income_to_equity=True,
                                voucher_number="OP-2026-00001", operation_key="k1",
                                batch_date=date(2026, 2, 15), object_count=1)
    assert number == 1
    with engine.connect() as conn:
        batch = conn.execute(select(tables.batch)).mappings().one()
        assert (batch["debit"], batch["credit"], batch["plug"]) == ("200.00", "0.00", "200.00")
        assert batch["income_to_equity"] is True
        assert batch["voucher_number"] == "OP-2026-00001"
        assert batch["operation_key"] == "k1"
        assert batch["batch_date"] == date(2026, 2, 15)
        entry = conn.execute(select(tables.batch_row)).mappings().one()
        assert (entry["debit"], entry["credit"], entry["row_role"]) == ("200.00", "0.00", "posted")


def test_chart_mode_is_stored(engine):
    tables = movein_tables(engine)
    held = _held(engine, "chart.csv", DATA_A)
    with engine.begin() as conn:
        batches.record(company_ctx(conn), "chart", held, "spreadsheet",
                       None, [{"row_no": 2, "local_kind": "account", "label": "1500 Equipment"}],
                       mode="add")
    with engine.connect() as conn:
        batch = conn.execute(select(tables.batch)).mappings().one()
        assert (batch["kind"], batch["mode"], batch["column_map"]) == ("chart", "add", None)


def test_unknown_total_and_bad_row_are_programming_errors(engine):
    tables = movein_tables(engine)
    held = _held(engine)
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        with pytest.raises(ValueError):
            batches.record(ctx, "customers", held, "spreadsheet", {}, [], count=3)
        with pytest.raises(ValueError):
            batches.record(ctx, "customers", held, "spreadsheet", {}, [{"local_kind": "customer"}])
        with pytest.raises(ValueError):
            batches.record(ctx, "customers", held, "spreadsheet", {},
                           [{"row_no": 1, "label": "Acme"}])
        with pytest.raises(ValueError):
            batches.record(ctx, "customers", held, "spreadsheet", {},
                           [{"row_no": 2, "label": "Acme", "amount": "1.00"}])


def test_signoff_read_answers_none_then_the_row(engine):
    tables = movein_tables(engine)
    with engine.connect() as conn:
        assert batches.signed_off(company_ctx(conn)) is None
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        conn.execute(tables.signoff.insert().values(
            id=new_id(), company_id=ctx.company_id, signed_on=date(2026, 2, 15), moved="0.00",
            journal_number=None, journal_voucher_id=None, created_by=PERSON, created_at=now(),
            operation_key=None))
    with engine.connect() as conn:
        row = batches.signed_off(company_ctx(conn))
        assert (row["signed_on"], row["moved"], row["journal_number"]) == (date(2026, 2, 15), "0.00", None)
