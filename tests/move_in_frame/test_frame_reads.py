"""`movein_status`: the batches with their old-to-new lines and the sign-off,
with and without one batch number; the reads' contracts and declarations."""
from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx, new_id, now

from erpclaw_move_in import batches, reads
from erpclaw_move_in.reads import CONTRACTS, DECLARES, MoveinStatus

from move_in_frame_helpers import hold_csv, movein_tables

PERSON = "owner"


def _status(engine, batch=None):
    with engine.connect() as conn:
        return reads.run_movein_status(company_ctx(conn), MoveinStatus(batch=batch))


def _record(engine, held, kind, rows, **totals):
    with engine.begin() as conn:
        return batches.record(company_ctx(conn), kind, held, "spreadsheet",
                              {"Customer": "customer"}, rows, **totals)


def _hold(engine, name, data):
    return hold_csv(engine, PERSON, name, data)


def _signoff(engine, moved="0.00", number=None):
    tables = movein_tables(engine)
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        conn.execute(tables.signoff.insert().values(
            id=new_id(), company_id=ctx.company_id, signed_on=date(2026, 2, 15), moved=moved,
            journal_number=number, journal_voucher_id=None, created_by=PERSON, created_at=now(),
            operation_key=None))


def test_contracts_and_declarations():
    assert [(contract.name, contract.plugin, contract.effect) for contract in CONTRACTS] == [
        ("movein_files", "move_in", "read"), ("movein_file_header", "move_in", "read"),
        ("movein_status", "move_in", "read")]
    assert set(DECLARES) == {"tool_areas"}
    assert [(name, place.area, place.place) for name, place in
            DECLARES["tool_areas"].items()] == [("movein_files", "move_in", 5),
                                                ("movein_file_header", "move_in", 10),
                                                ("movein_status", "move_in", 110)]


def test_status_without_batches_answers_empty(engine):
    movein_tables(engine)
    result = _status(engine)
    assert result.data == {"batches": [], "signoff": None}
    assert result.text == "No move-in batch yet."
    assert result.amounts == []


def test_status_lists_every_batch_oldest_first(engine):
    tables = movein_tables(engine)
    held_a = _hold(engine, "a.csv", b"Customer,Email\nAcme,a@x\n")
    held_b = _hold(engine, "b.csv", b"Supplier,Email\nInitech,i@x\n")
    _record(engine, held_a, "customers", [
        {"row_no": 2, "old_ref": "C-001", "local_kind": "customer", "label": "Acme Corporation"},
        {"row_no": 3, "old_ref": "C-002", "local_kind": "customer", "label": "Hooli"}])
    _record(engine, held_b, "suppliers", [
        {"row_no": 2, "old_ref": "V-001", "local_kind": "supplier", "label": "Initech Supply"}],
        total=None)
    result = _status(engine)
    with engine.connect() as conn:
        today = company_ctx(conn).today.isoformat()
    assert result.data == {
        "batches": [
            {"id": 1, "kind": "customers", "file": "a.csv", "source": "spreadsheet", "rows": 2,
             "total": None, "date": today, "state": "committed",
             "lines": [{"row": 2, "old_id": "C-001", "local": "Acme Corporation"},
                       {"row": 3, "old_id": "C-002", "local": "Hooli"}]},
            {"id": 2, "kind": "suppliers", "file": "b.csv", "source": "spreadsheet", "rows": 1,
             "total": None, "date": today, "state": "committed",
             "lines": [{"row": 2, "old_id": "V-001", "local": "Initech Supply"}]}],
        "signoff": None}
    assert result.text == "2 move-in batches."


def test_status_with_a_batch_answers_that_batch(engine):
    movein_tables(engine)
    _record(engine, _hold(engine, "a.csv", b"Customer,Email\nAcme,a@x\n"), "customers", [
        {"row_no": 2, "old_ref": "C-001", "local_kind": "customer", "label": "Acme"}])
    result = _status(engine, batch=1)
    assert [batch["id"] for batch in result.data["batches"]] == [1]
    assert result.data["batches"][0]["lines"] == [{"row": 2, "old_id": "C-001", "local": "Acme"}]
    assert result.text == "1 move-in batch."


def test_status_with_an_unknown_batch_refuses(engine):
    movein_tables(engine)
    with pytest.raises(Refusal) as caught:
        _status(engine, batch=7)
    assert caught.value.code == "batch_unknown"
    assert str(caught.value) == "There is no move-in batch 7."


def test_status_without_a_batch_caps_lines_at_twenty(engine):
    movein_tables(engine)
    held = _hold(engine, "many.csv", b"Customer,Email\n" + b"Acme,a@x\n" * 21)
    _record(engine, held, "customers", [
        {"row_no": n, "old_ref": f"C-{n:03d}", "local_kind": "customer", "label": f"Acme {n}"}
        for n in range(2, 23)])
    result = _status(engine)
    batch = result.data["batches"][0]
    assert [line["row"] for line in batch["lines"]] == list(range(2, 22))
    assert batch["more"] == 1
    full = _status(engine, batch=1)
    assert len(full.data["batches"][0]["lines"]) == 21
    assert "more" not in full.data["batches"][0]


def test_status_balances_lines_name_account_debit_credit_and_role(engine):
    tables = movein_tables(engine)
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        accounts = {row.number: row.id for row in conn.execute(select(
            m.account.c.id, m.account.c.number).where(
                m.account.c.company_id == ctx.company_id,
                m.account.c.number.in_(["1100", "1200"]))).mappings()}
    assert set(accounts) == {"1100", "1200"}
    held = _hold(engine, "tb.csv", b"Account,Debit,Credit\n1100,200.00,\n1200,50.00,\n")
    _record(engine, held, "balances", [
        {"row_no": 2, "local_kind": "account", "label": "1100 Bank", "account_id": accounts["1100"],
         "debit": "200.00", "credit": "0.00", "row_role": "posted"},
        {"row_no": 3, "local_kind": "account", "label": "1200", "account_id": accounts["1200"],
         "debit": "50.00", "credit": "0.00", "row_role": "check"}],
        debit="250.00", credit="0.00", plug="250.00")
    result = _status(engine)
    batch = result.data["batches"][0]
    assert batch["kind"] == "balances"
    assert batch["lines"] == [
        {"row": 2, "account": "1100 Bank", "debit": "200.00", "credit": "0.00", "role": "posted"},
        {"row": 3, "account": "1200 Accounts Receivable", "debit": "50.00", "credit": "0.00",
         "role": "check"}]


def test_status_names_the_signoff(engine):
    movein_tables(engine)
    _record(engine, _hold(engine, "a.csv", b"Customer,Email\nAcme,a@x\n"), "customers", [
        {"row_no": 2, "local_kind": "customer", "label": "Acme"}])
    _signoff(engine, moved="-2869.75", number="JE-2026-00001")
    result = _status(engine)
    assert result.data["signoff"] == {"date": "2026-02-15", "moved": "-2869.75",
                                      "number": "JE-2026-00001"}
    assert result.text == "1 move-in batch. Signed off on 2026-02-15."


def test_status_read_writes_nothing(engine):
    tables = movein_tables(engine)
    held = _hold(engine, "a.csv", b"Customer,Email\nAcme,a@x\n")
    _record(engine, held, "customers", [{"row_no": 2, "label": "Acme"}])
    with engine.connect() as conn:
        before = conn.execute(select(m.upload.c.id)).all()
        _status(engine)
        _status(engine, batch=1)
        after = conn.execute(select(m.upload.c.id)).all()
        batches = conn.execute(select(tables.batch.c.id)).all()
    assert before == after
    assert len(batches) == 1
