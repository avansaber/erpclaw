"""The move-in tables: one batch per committed file, one row per data row, one sign-off per books."""
from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from conftest import drop_everything, empty_books

import erpclaw_move_in.tables as t
from erpclaw_core import db
from erpclaw_core import models as m
from erpclaw_core import setup
from erpclaw_core.common import new_id, now


@pytest.fixture
def fresh():
    eng = empty_books()
    try:
        cid = setup.create_company(eng, "Fresh Co")
        db.mark_demo(eng)
        yield eng, cid
    finally:
        drop_everything(eng)
        eng.dispose()


def _batch(company_id, **over):
    values = {
        "id": new_id(), "company_id": company_id, "number": 1, "kind": "customers",
        "file_name": "customers.csv", "file_sha256": "a" * 64, "source": "spreadsheet",
        "column_map": None, "mode": None, "row_count": 3, "object_count": 3,
        "total": None, "debit": None, "credit": None, "plug": None,
        "voucher_number": None, "batch_date": date(2026, 1, 1),
        "created_by": "owner", "created_at": now(), "operation_key": new_id(),
    }
    values.update(over)
    return values


def _row(company_id, batch_id, **over):
    values = {
        "id": new_id(), "company_id": company_id, "batch_id": batch_id, "row_no": 2,
        "old_ref": None, "local_kind": None, "local_id": None, "label": None,
        "account_id": None, "debit": None, "credit": None, "row_role": None,
    }
    values.update(over)
    return values


def _signoff(company_id, **over):
    values = {
        "id": new_id(), "company_id": company_id, "signed_on": date(2026, 1, 1), "moved": "0.00",
        "journal_number": None, "journal_voucher_id": None,
        "created_by": "owner", "created_at": now(), "operation_key": new_id(),
    }
    values.update(over)
    return values


def _account_id(eng, company_id):
    with eng.connect() as conn:
        return conn.execute(select(m.account.c.id).where(
            m.account.c.company_id == company_id).order_by(m.account.c.number).limit(1)).scalar_one()


def test_batch_row_and_signoff_round_trip(fresh):
    eng, cid = fresh
    with eng.begin() as conn:
        conn.execute(t.batch.insert().values(_batch(cid)))
        bid = conn.execute(select(t.batch.c.id).where(t.batch.c.company_id == cid)).scalar_one()
        conn.execute(t.batch_row.insert().values(_row(
            cid, bid, old_ref="C-118", local_kind="customer", local_id=new_id(), label="Harborlight",
            account_id=_account_id(eng, cid), debit="1200.00", row_role="posted")))
        conn.execute(t.signoff.insert().values(_signoff(cid)))
    with eng.connect() as conn:
        got = conn.execute(select(t.batch).where(t.batch.c.id == bid)).mappings().one()
        assert got["number"] == 1 and got["kind"] == "customers" and got["state"] == "committed"
        assert got["income_to_equity"] is False
        kept = conn.execute(select(t.batch_row).where(t.batch_row.c.batch_id == bid)).mappings().one()
        assert kept["row_no"] == 2 and kept["label"] == "Harborlight" and kept["debit"] == "1200.00"
        done = conn.execute(select(t.signoff).where(t.signoff.c.company_id == cid)).mappings().one()
        assert done["moved"] == "0.00"


def test_a_negative_plug_inserts(fresh):
    eng, cid = fresh
    with eng.begin() as conn:
        conn.execute(t.batch.insert().values(_batch(
            cid, kind="balances", file_name="trial.csv", debit="23950.50", credit="23950.50", plug="-2869.75")))
    with eng.connect() as conn:
        assert conn.execute(select(t.batch.c.plug).where(t.batch.c.company_id == cid)).scalar_one() == "-2869.75"


def _refuses(eng, table, values, match):
    if match.startswith("uq_"):
        match = f"(?:{match}|UNIQUE constraint failed)"
    elif match.startswith("fk_"):
        match = f"(?:{match}|FOREIGN KEY constraint failed)"
    with pytest.raises(IntegrityError, match=match):
        with eng.begin() as conn:
            conn.execute(table.insert().values(values))


def test_each_check_refuses(fresh):
    eng, cid = fresh
    _refuses(eng, t.batch, _batch(cid, kind="parties"), "ck_movein_batch_kind")
    _refuses(eng, t.batch, _batch(cid, source="desktop"), "ck_movein_batch_source")
    _refuses(eng, t.batch, _batch(cid, state="draft"), "ck_movein_batch_state")
    _refuses(eng, t.batch, _batch(cid, number=0), "ck_movein_batch_number")
    _refuses(eng, t.batch, _batch(cid, mode="merge"), "ck_movein_batch_mode")
    _refuses(eng, t.batch, _batch(cid, total="12a.00"), "ck_movein_batch_total_decimal")
    _refuses(eng, t.batch, _batch(cid, total="-12a.00"), "ck_movein_batch_total_decimal")
    _refuses(eng, t.signoff, _signoff(cid, moved="abc"), "ck_movein_signoff_moved_decimal")
    with eng.begin() as conn:
        conn.execute(t.batch.insert().values(_batch(cid)))
        bid = conn.execute(select(t.batch.c.id).where(t.batch.c.company_id == cid)).scalar_one()
    _refuses(eng, t.batch_row, _row(cid, bid, row_no=1), "ck_movein_row_row_no")
    _refuses(eng, t.batch_row, _row(cid, bid, row_role="other"), "ck_movein_row_role")
    _refuses(eng, t.batch_row, _row(cid, bid, local_kind="order"), "ck_movein_row_local_kind")


def test_a_second_batch_of_one_number_refuses(fresh):
    eng, cid = fresh
    with eng.begin() as conn:
        conn.execute(t.batch.insert().values(_batch(cid)))
    _refuses(eng, t.batch, _batch(cid, file_name="again.csv", file_sha256="b" * 64),
             "uq_movein_batch_number")


def test_a_second_batch_of_one_hash_refuses_across_kinds(fresh):
    eng, cid = fresh
    with eng.begin() as conn:
        conn.execute(t.batch.insert().values(_batch(cid)))
    _refuses(eng, t.batch, _batch(cid, number=2, kind="balances", file_name="trial.csv"),
             "uq_movein_batch_file")


def test_a_second_signoff_refuses(fresh):
    eng, cid = fresh
    with eng.begin() as conn:
        conn.execute(t.signoff.insert().values(_signoff(cid)))
    _refuses(eng, t.signoff, _signoff(cid, moved="10.00"), "uq_movein_signoff_company")


def test_a_second_row_of_one_batch_and_line_refuses(fresh):
    eng, cid = fresh
    with eng.begin() as conn:
        conn.execute(t.batch.insert().values(_batch(cid)))
        bid = conn.execute(select(t.batch.c.id).where(t.batch.c.company_id == cid)).scalar_one()
        conn.execute(t.batch_row.insert().values(_row(cid, bid)))
    _refuses(eng, t.batch_row, _row(cid, bid), "uq_movein_row_batch_row")
