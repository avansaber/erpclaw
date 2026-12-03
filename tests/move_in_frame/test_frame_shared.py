"""The frame's shared helpers: the sign-off refusal, the batch find, the old
id check and link, the party add, and the batch and sign-off planters."""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx

from erpclaw_move_in import batches, column_map

from move_in_frame_helpers import movein_tables, plant_batch, plant_signoff

PERSON = "owner"
SOURCE = "spreadsheet"


def _check(engine, **over):
    params = {"row_no": 2, "kind": "customer", "source": SOURCE,
              "old_id": "C-001", "label": "Newcomer Ltd"}
    params.update(over)
    with engine.begin() as conn:
        column_map.check_old_id_and_link(company_ctx(conn), **params)


def test_no_signoff_passes_the_signoff_check(engine):
    movein_tables(engine)
    with engine.connect() as conn:
        batches.refuse_if_signed_off(company_ctx(conn))


def test_signed_off_books_refuse_a_posting_import(engine):
    movein_tables(engine)
    plant_signoff(engine, date(2026, 2, 15), moved="-2869.75", number="JE-2026-00001")
    with engine.connect() as conn:
        with pytest.raises(Refusal) as caught:
            batches.refuse_if_signed_off(company_ctx(conn))
    assert caught.value.code == "movein_signed_off"
    assert str(caught.value) == ("This move was signed off on 15 Feb 2026; "
                                 "enter a later open item by hand.")


def test_find_batch_answers_none_with_no_batch(engine):
    movein_tables(engine)
    with engine.connect() as conn:
        assert batches.find_batch(company_ctx(conn)) is None
        assert batches.find_batch(company_ctx(conn), "balances") is None


def test_find_batch_answers_the_oldest_of_a_kind(engine):
    movein_tables(engine)
    assert plant_batch(engine, "customers", name="buyers.csv") == 1
    assert plant_batch(engine, "suppliers", name="vendors.csv") == 2
    assert plant_batch(engine, "customers", name="more.csv") == 3
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        first = batches.find_batch(ctx)
        assert (first["number"], first["kind"]) == (1, "customers")
        assert first["file_name"] == "buyers.csv"
        assert batches.find_batch(ctx, "suppliers")["number"] == 2
        assert batches.find_batch(ctx, "customers")["number"] == 1
        assert batches.find_batch(ctx, "balances") is None


def test_plant_batch_stores_explicit_rows_and_totals(engine):
    tables = movein_tables(engine)
    rows = [{"row_no": 2, "old_ref": "QB-101", "local_kind": "invoice",
             "local_id": None, "label": "INV-2026-00001"}]
    assert plant_batch(engine, "open_invoices", name="invoices.csv", rows=rows,
                       total=Decimal("2450.50")) == 1
    with engine.connect() as conn:
        batch = conn.execute(select(tables.batch)).mappings().one()
        assert (batch["file_name"], batch["total"], batch["row_count"]) == (
            "invoices.csv", "2450.50", 1)
        assert batch["column_map"] == '{"Name": "invoice"}'
        entry = conn.execute(select(tables.batch_row)).mappings().one()
        assert (entry["row_no"], entry["old_ref"], entry["label"]) == (
            2, "QB-101", "INV-2026-00001")


def test_plant_chart_batch_carries_no_map(engine):
    tables = movein_tables(engine)
    plant_batch(engine, "chart", mode="add")
    with engine.connect() as conn:
        batch = conn.execute(select(tables.batch)).mappings().one()
        assert (batch["kind"], batch["mode"], batch["column_map"]) == ("chart", "add", None)


def test_free_old_id_passes_and_is_remembered(engine):
    seen: dict[str, str] = {}
    _check(engine, seen=seen)
    assert seen == {"C-001": "Newcomer Ltd"}


def test_old_id_twice_in_the_file_names_the_first_row(engine):
    seen: dict[str, str] = {}
    _check(engine, seen=seen)
    with pytest.raises(Refusal) as caught:
        _check(engine, row_no=4, label="Newcomer Branch", seen=seen)
    assert caught.value.code == "import_row"
    assert str(caught.value) == "Row 4: old id C-001 already names Newcomer Ltd."


def test_old_id_taken_in_the_books_names_its_holder(engine):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        pid = column_map.add_party(ctx, "customer", "Newcomer Ltd", file="buyers.csv",
                                   email="ap@newcomer.example", city="Austin")
        column_map.check_old_id_and_link(ctx, row_no=2, kind="customer", source=SOURCE,
                                         old_id="C-001", label="Newcomer Ltd",
                                         local_id=pid)
    with engine.begin() as conn:
        with pytest.raises(Refusal) as caught:
            column_map.check_old_id_and_link(
                company_ctx(conn), row_no=3, kind="customer", source=SOURCE,
                old_id="C-001", label="Newcomer Duplicate")
    assert caught.value.code == "import_row"
    assert str(caught.value) == "Row 3: old id C-001 already names Newcomer Ltd."


def test_commit_link_writes_the_outside_id(engine):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        pid = column_map.add_party(ctx, "supplier", "Newcomer Supplies", file="vendors.csv")
        column_map.check_old_id_and_link(ctx, row_no=2, kind="supplier", source=SOURCE,
                                         old_id="V-001", label="Newcomer Supplies", local_id=pid)
    with engine.connect() as conn:
        link = conn.execute(select(m.external_ref).where(
            m.external_ref.c.company_id == company_ctx(conn).company_id)).mappings().one()
        assert (link["external_system"], link["object_type"], link["external_id"]) == (
            SOURCE, "supplier", "V-001")
        assert link["local_id"] == pid


def test_same_old_id_under_another_source_or_kind_passes(engine):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        pid = column_map.add_party(ctx, "customer", "Newcomer Ltd", file="buyers.csv")
        column_map.check_old_id_and_link(ctx, row_no=2, kind="customer", source=SOURCE,
                                         old_id="C-001", label="Newcomer Ltd",
                                         local_id=pid)
    _check(engine, source="other-system")
    _check(engine, kind="item", label="Copper Wire")


def test_add_party_writes_the_party_and_the_hand_cards_audit_row(engine):
    with engine.begin() as conn:
        pid = column_map.add_party(company_ctx(conn), "customer", "Newcomer Ltd",
                                   file="buyers.csv", email="ap@newcomer.example", city="Austin")
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        party = conn.execute(select(m.party).where(m.party.c.id == pid)).mappings().one()
        assert (party["company_id"], party["kind"], party["name"], party["email"],
                party["city"]) == (ctx.company_id, "customer", "Newcomer Ltd",
                                   "ap@newcomer.example", "Austin")
        logged = conn.execute(select(m.audit_log).where(
            m.audit_log.c.company_id == ctx.company_id,
            m.audit_log.c.action == "add_customer")).mappings().one()
        assert (logged["document_type"], logged["document_id"]) == ("party", pid)
        assert json.loads(logged["detail"]) == {"name": "Newcomer Ltd",
                                                "email": "ap@newcomer.example", "city": "Austin",
                                                "file": "buyers.csv"}


def test_add_supplier_audits_add_supplier(engine):
    with engine.begin() as conn:
        pid = column_map.add_party(company_ctx(conn), "supplier", "Newcomer Supplies", file="vendors.csv")
    with engine.connect() as conn:
        logged = conn.execute(select(m.audit_log).where(
            m.audit_log.c.company_id == company_ctx(conn).company_id,
            m.audit_log.c.action == "add_supplier")).mappings().one()
        assert logged["document_id"] == pid
        assert json.loads(logged["detail"])["file"] == "vendors.csv"
