"""The planted kind through the frame: plan, card, batch 1 then 2, and the
second import of the same bytes refused across the books."""
from __future__ import annotations

import pytest

from erpclaw_core.common import Refusal, company_ctx

from erpclaw_move_in import batches

import planted_movein_kind as kind
from move_in_frame_helpers import hold_csv, movein_tables

PERSON = "owner"
DATA_A = (b"Customer,Email,City,Old ID\nAcme Corporation,ap@acme.example,Austin,C-001\n"
          b"Hooli,hello@hooli.example,,C-002\nWayne Enterprises,,,C-003\n")


def _plan(engine, name, mapping):
    tables = movein_tables(engine)
    with engine.connect() as conn:
        return kind.plan(company_ctx(conn), name, mapping)


def _commit(engine, planned):
    with engine.begin() as conn:
        return kind.commit(company_ctx(conn), planned)


def test_planted_kind_imports_batch_1_with_its_card(engine):
    movein_tables(engine)
    hold_csv(engine, PERSON, "buyers.csv", DATA_A)
    mapping = {"Customer": "customer", "Email": "email", "City": "city", "Old ID": "old_id"}
    planned = _plan(engine, "buyers.csv", mapping)
    with engine.connect() as conn:
        shown = kind.preview_lines(company_ctx(conn), planned)
    made = shown.card().as_dict()
    assert made["title"] == "Import customers"
    assert made["lines"][:5] == [
        ["File", "buyers.csv"], ["Kind", "customers"], ["Source", "spreadsheet"],
        ["Column map", "Customer to customer, Email to email, City to city, Old ID to old_id"],
        ["Rows", "3 rows"]]
    assert made["lines"][5:8] == [
        ["Row 2", "Acme Corporation, ap@acme.example, Austin, old id C-001"],
        ["Row 3", "Hooli, hello@hooli.example, old id C-002"],
        ["Row 4", "Wayne Enterprises, old id C-003"]]
    assert made["books"] == ["Nothing is posted."]
    assert made["amounts"] == []
    assert "filled_in" not in made
    assert _commit(engine, planned) == 1


def test_planted_kind_second_file_is_batch_2(engine):
    movein_tables(engine)
    hold_csv(engine, PERSON, "a.csv", DATA_A)
    hold_csv(engine, PERSON, "b.csv", b"Customer,Email\nInitech,i@x\n")
    mapping = {"Customer": "customer", "Email": "email", "City": "city", "Old ID": "old_id"}
    assert _commit(engine, _plan(engine, "a.csv", mapping)) == 1
    assert _commit(engine, _plan(engine, "b.csv", {"Customer": "customer", "Email": "email"})) == 2


def test_planted_kind_same_bytes_refuse_at_plan(engine):
    movein_tables(engine)
    hold_csv(engine, PERSON, "buyers.csv", DATA_A)
    mapping = {"Customer": "customer"}
    assert _commit(engine, _plan(engine, "buyers.csv", mapping)) == 1
    with pytest.raises(Refusal) as caught:
        _plan(engine, "buyers.csv", mapping)
    assert caught.value.code == "file_already_imported"
    assert str(caught.value) == "buyers.csv was already imported as batch 1."


def test_planted_kind_card_past_twenty_rows(engine):
    movein_tables(engine)
    hold_csv(engine, PERSON, "many.csv", b"Customer,Email\n" + b"Acme,a@x\n" * 21)
    planned = _plan(engine, "many.csv", {"Customer": "customer", "Email": "email"})
    with engine.connect() as conn:
        made = kind.preview_lines(company_ctx(conn), planned).card().as_dict()
    assert made["lines"][4] == ["Rows", "21 rows"]
    assert [label for label, _ in made["lines"][5:25]] == [f"Row {n}" for n in range(2, 22)]
    assert made["lines"][25] == ["More", "and 1 more rows"]
    assert _commit(engine, planned) == 1


def test_planted_kind_empty_name_refuses_its_row(engine):
    movein_tables(engine)
    hold_csv(engine, PERSON, "buyers.csv", b"Customer,Email\n,empty@x\n")
    planned = _plan(engine, "buyers.csv", {"Customer": "customer", "Email": "email"})
    with engine.begin() as conn:
        with pytest.raises(Refusal) as caught:
            kind.commit(company_ctx(conn), planned)
    assert caught.value.code == "import_row"
    assert str(caught.value) == "Row 2: the customer name is empty."
    with engine.connect() as conn:
        batches.check_new_file(company_ctx(conn), planned["held"])
