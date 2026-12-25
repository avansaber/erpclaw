"""Short sortable codes on tag kinds and tag values, through the door on fresh made-up books.

A kind's code is unique in its company; a value's code is unique in its kind. Codes sort coded items first by code
as typed, with uncoded items after in creation order. A tag is still named by its name, never by its code.
"""
from __future__ import annotations

import json

import pytest
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError, IntegrityError

from bookdiff import changes, snapshot
from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m
from erpclaw_core.common import new_id, now
from erpclaw_core.plugins import REGISTRY, load_plugins

NOTHING_POSTED = {"text": "Nothing is posted.", "amount": None}


@pytest.fixture
def books():
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Tag Code Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _approve(eng, owner, action, fields):
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _rows(eng, table, **where):
    with eng.connect() as conn:
        q = select(table)
        for column, value in where.items():
            q = q.where(table.c[column] == value)
        return [dict(r) for r in conn.execute(q).mappings().all()]


def test_add_dimension_kind_with_code_card_result_and_audit(books):
    eng, owner = books
    card = door.act(eng, "add_dimension_kind", {"name": "Department", "code": "DEPT"}, owner)
    assert card["kind"] == "card", card
    assert card["title"] == "Name a tag kind"
    assert card["rows"] == [{"label": "Company", "value": "Tag Code Co", "amounts": []},
                            {"label": "Kind", "value": "Department", "amounts": []},
                            {"label": "Code", "value": "DEPT", "amounts": []},
                            {"label": "Next", "value": "Name its values next with add_dimension_value.",
                             "amounts": []}]
    assert card["books"] == [NOTHING_POSTED]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == "Named the tag kind Department (code DEPT)."
    assert posted["data"] == {"name": "Department", "code": "DEPT"}
    assert _rows(eng, m.dimension_type, name="Department")[0]["code"] == "DEPT"
    audits = _rows(eng, m.audit_log, action="add_dimension_kind")
    assert len(audits) == 1
    assert json.loads(audits[0]["detail"]) == {"name": "Department", "code": "DEPT"}


def test_add_dimension_value_with_code_card_and_result(books):
    eng, owner = books
    _approve(eng, owner, "add_dimension_kind", {"name": "Department", "code": "DEPT"})
    card = door.act(eng, "add_dimension_value",
                    {"kind": "Department", "name": "Ops", "code": "D02"}, owner)
    assert card["kind"] == "card", card
    assert card["title"] == "Name a tag value"
    assert card["rows"] == [{"label": "Company", "value": "Tag Code Co", "amounts": []},
                            {"label": "Kind", "value": "Department", "amounts": []},
                            {"label": "Value", "value": "Ops", "amounts": []},
                            {"label": "Code", "value": "D02", "amounts": []}]
    assert card["books"] == [NOTHING_POSTED]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == "Named the Department tag Ops (code D02)."
    assert posted["data"] == {"kind": "Department", "name": "Ops", "code": "D02"}
    assert _rows(eng, m.dimension_value, name="Ops")[0]["code"] == "D02"


@pytest.mark.parametrize("blank", ["", "   "])
def test_blank_code_counts_as_none(books, blank):
    eng, owner = books
    card = door.act(eng, "add_dimension_kind", {"name": "Department", "code": blank}, owner)
    assert card["kind"] == "card", card
    assert [row["label"] for row in card["rows"]] == ["Company", "Kind", "Next"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["text"] == "Named the tag kind Department."
    assert posted["data"] == {"name": "Department", "code": None}
    card = door.act(eng, "add_dimension_value",
                    {"kind": "Department", "name": "Sales", "code": blank}, owner)
    assert card["kind"] == "card", card
    assert [row["label"] for row in card["rows"]] == ["Company", "Kind", "Value"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["text"] == "Named the Department tag Sales."
    assert posted["data"] == {"kind": "Department", "name": "Sales", "code": None}
    assert _rows(eng, m.dimension_type, name="Department")[0]["code"] is None
    assert _rows(eng, m.dimension_value, name="Sales")[0]["code"] is None


@pytest.mark.parametrize("bad", ["a b", "-D", ".D", "D_02", "D/02"])
def test_bad_shape_refused_after_the_name_checks(books, bad):
    eng, owner = books
    out = door.act(eng, "add_dimension_kind", {"name": "Department", "code": bad}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "code_bad_shape"
    assert out["text"] == "A code holds letters, digits, dots and dashes, and starts with a letter or digit."
    _approve(eng, owner, "add_dimension_kind", {"name": "Department"})
    out = door.act(eng, "add_dimension_value",
                   {"kind": "Department", "name": "Ops", "code": bad}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "code_bad_shape"
    assert out["text"] == "A code holds letters, digits, dots and dashes, and starts with a letter or digit."
    # The name checks run first: a taken name with a bad code refuses on the name.
    out = door.act(eng, "add_dimension_kind", {"name": "Department", "code": bad}, owner)
    assert (out["kind"], out["code"]) == ("refusal", "dimension_kind_exists"), out
    _approve(eng, owner, "add_dimension_value", {"kind": "Department", "name": "Sales"})
    out = door.act(eng, "add_dimension_value",
                   {"kind": "Department", "name": "Sales", "code": bad}, owner)
    assert (out["kind"], out["code"]) == ("refusal", "dimension_value_exists"), out
    assert _rows(eng, m.dimension_type, name="Department")[0]["code"] is None


def test_used_code_refused_after_a_free_name(books):
    eng, owner = books
    _approve(eng, owner, "add_dimension_kind", {"name": "Department", "code": "DEPT"})
    out = door.act(eng, "add_dimension_kind", {"name": "Project", "code": "DEPT"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "code_used"
    assert out["text"] == "DEPT is already used by the tag kind Department."
    # A taken name with a used code still refuses on the name first.
    out = door.act(eng, "add_dimension_kind", {"name": "Department", "code": "DEPT"}, owner)
    assert (out["kind"], out["code"]) == ("refusal", "dimension_kind_exists"), out
    _approve(eng, owner, "add_dimension_value",
             {"kind": "Department", "name": "Sales", "code": "D02"})
    out = door.act(eng, "add_dimension_value",
                   {"kind": "Department", "name": "Ops", "code": "D02"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "code_used"
    assert out["text"] == "D02 is already used in Department."
    out = door.act(eng, "add_dimension_value",
                   {"kind": "Department", "name": "Sales", "code": "D02"}, owner)
    assert (out["kind"], out["code"]) == ("refusal", "dimension_value_exists"), out


def test_same_value_code_in_another_kind_is_accepted(books):
    eng, owner = books
    _approve(eng, owner, "add_dimension_kind", {"name": "Department"})
    _approve(eng, owner, "add_dimension_kind", {"name": "Project"})
    _, first = _approve(eng, owner, "add_dimension_value",
                        {"kind": "Department", "name": "Ops", "code": "D02"})
    assert first["data"] == {"kind": "Department", "name": "Ops", "code": "D02"}
    _, second = _approve(eng, owner, "add_dimension_value",
                         {"kind": "Project", "name": "Harbor", "code": "D02"})
    assert second["data"] == {"kind": "Project", "name": "Harbor", "code": "D02"}


def test_codes_are_case_sensitive_and_stored_as_typed(books):
    eng, owner = books
    _approve(eng, owner, "add_dimension_kind", {"name": "Department", "code": "DEPT"})
    _, posted = _approve(eng, owner, "add_dimension_kind", {"name": "Section", "code": "dept"})
    assert posted["data"] == {"name": "Section", "code": "dept"}
    _, posted = _approve(eng, owner, "add_dimension_value",
                         {"kind": "Department", "name": "Ops", "code": "D.02-A"})
    assert posted["data"]["code"] == "D.02-A"
    assert _rows(eng, m.dimension_value, name="Ops")[0]["code"] == "D.02-A"


def test_ten_character_code_accepted_eleven_refused_by_the_schema(books):
    eng, owner = books
    _, posted = _approve(eng, owner, "add_dimension_kind",
                         {"name": "Department", "code": "D012345678"})
    assert posted["data"] == {"name": "Department", "code": "D012345678"}
    before = snapshot(eng)
    out = door.act(eng, "add_dimension_kind", {"name": "Project", "code": "D0123456789"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "invalid_field" and out["field"] == "code", out
    assert changes(before, snapshot(eng)) == {}


def test_list_dimensions_shows_codes_sorted_before_uncoded(books):
    eng, owner = books
    _approve(eng, owner, "add_dimension_kind", {"name": "Department", "code": "DEPT"})
    _approve(eng, owner, "add_dimension_kind", {"name": "Project"})
    # Made D10, D02, D01 in that order; they list D01, D02, D10, then the uncoded value.
    _approve(eng, owner, "add_dimension_value",
             {"kind": "Department", "name": "Yard", "code": "D10"})
    _approve(eng, owner, "add_dimension_value",
             {"kind": "Department", "name": "Ops", "code": "D02"})
    _approve(eng, owner, "freeze_dimension_value", {"kind": "Department", "value": "Ops"})
    _approve(eng, owner, "add_dimension_value",
             {"kind": "Department", "name": "Sales", "code": "D01"})
    _, posted = _approve(eng, owner, "add_dimension_value",
                         {"kind": "Department", "name": "Spare"})
    assert posted["data"]["code"] is None
    _approve(eng, owner, "add_dimension_value", {"kind": "Project", "name": "Harbor"})
    out = door.act(eng, "list_dimensions", {}, owner)
    assert out["kind"] == "read", out
    assert out["text"] == ("Tag kinds: 2.\n"
                           "  DEPT Department: D01 Sales, D02 Ops (frozen), D10 Yard, Spare\n"
                           "  Project: Harbor")
    assert out["data"] == {"kinds": [
        {"name": "Department", "code": "DEPT",
         "values": [{"name": "Sales", "code": "D01", "frozen": False},
                    {"name": "Ops", "code": "D02", "frozen": True},
                    {"name": "Yard", "code": "D10", "frozen": False},
                    {"name": "Spare", "code": None, "frozen": False}]},
        {"name": "Project", "code": None,
         "values": [{"name": "Harbor", "code": None, "frozen": False}]}]}
    one = door.act(eng, "list_dimensions", {"kind": "Department"}, owner)
    assert one["kind"] == "read", one
    assert one["text"] == ("Tag kinds: 1.\n"
                           "  DEPT Department: D01 Sales, D02 Ops (frozen), D10 Yard, Spare")
    assert one["data"]["kinds"][0]["code"] == "DEPT"


def test_a_kind_or_value_without_a_code_behaves_as_today(books):
    eng, owner = books
    card, posted = _approve(eng, owner, "add_dimension_kind", {"name": "Department"})
    assert [row["label"] for row in card["rows"]] == ["Company", "Kind", "Next"]
    assert posted["text"] == "Named the tag kind Department."
    card, posted = _approve(eng, owner, "add_dimension_value",
                            {"kind": "Department", "name": "Sales"})
    assert [row["label"] for row in card["rows"]] == ["Company", "Kind", "Value"]
    assert posted["text"] == "Named the Department tag Sales."
    card, _ = _approve(eng, owner, "add_dimension_value", {"kind": "Department", "name": "Ops"})
    assert [row["label"] for row in card["rows"]] == ["Company", "Kind", "Value"]
    out = door.act(eng, "list_dimensions", {}, owner)
    assert out["text"] == "Tag kinds: 1.\n  Department: Sales, Ops"


def test_posting_with_coded_tags_changes_no_posting(books):
    eng, owner = books
    _approve(eng, owner, "add_dimension_kind", {"name": "Department", "code": "DEPT"})
    _approve(eng, owner, "add_dimension_value",
             {"kind": "Department", "name": "Sales", "code": "D01"})
    _approve(eng, owner, "add_dimension_value",
             {"kind": "Department", "name": "Ops", "code": "D02"})
    _, posted = _approve(eng, owner, "record_journal", {
        "date": "2026-10-15", "memo": "Tagged",
        "lines": [{"account": "1100", "debit": "500.00", "credit": None,
                   "dimensions": {"Department": "Sales"}},
                  {"account": "4100", "debit": None, "credit": "500.00",
                   "dimensions": {"Department": "Sales"}}]})
    assert posted["data"]["total"] == "500.00"
    assert [(line["account"], line["side"], line["amount"]) for posting in posted["ledger"]
            for line in posting["lines"]] == [("1100", "debit", "500.00"),
                                              ("4100", "credit", "500.00")]
    grouped = door.act(eng, "list_tagged_lines", {"group_by": "kind"}, owner)
    assert grouped["kind"] == "read", grouped
    assert grouped["data"]["groups"] == [{"value": "Sales", "debit": "0.00", "credit": "500.00", "net": "-500.00"}]
    assert grouped["text"] == ("Tagged lines: 2. By tag value:\n  Sales: -500.00\n"
                               "  Lines on other accounts: 500.00, not in the total\n"
                               "  Total: -500.00, debits less credits")


def test_a_tag_is_named_by_its_name_never_its_code(books):
    eng, owner = books
    _approve(eng, owner, "add_dimension_kind", {"name": "Department", "code": "DEPT"})
    _approve(eng, owner, "add_dimension_value",
             {"kind": "Department", "name": "Ops", "code": "D02"})
    before = snapshot(eng)
    out = door.act(eng, "record_journal", {
        "date": "2026-10-15",
        "lines": [{"account": "1100", "debit": "10.00", "credit": None, "dimensions": {"Department": "D02"}},
                  {"account": "4100", "debit": None, "credit": "10.00"}]}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "dimension_value_unknown"
    assert out["text"] == "I can't find a 'Department' tag called 'D02'."
    assert [c["label"] for c in out["choices"]] == ["Ops"]
    assert changes(before, snapshot(eng)) == {}


@pytest.mark.postgres_only("roles and grants")
def test_the_database_holds_the_unique_and_shape_rules(books):
    eng, owner = books
    _approve(eng, owner, "add_dimension_kind", {"name": "Department", "code": "DEPT"})
    _approve(eng, owner, "add_dimension_value",
             {"kind": "Department", "name": "Sales", "code": "D01"})
    with eng.connect() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        tid = conn.execute(select(m.dimension_type.c.id).where(
            m.dimension_type.c.company_id == cid,
            m.dimension_type.c.name == "Department")).scalar_one()

    def attempt(values, table):
        with eng.begin() as conn:
            with pytest.raises((DBAPIError, IntegrityError)):
                conn.execute(table.insert().values(**values))

    # A duplicate kind code in the company, a duplicate value code in the kind.
    attempt({"id": new_id(), "company_id": cid, "name": "Project", "code": "DEPT",
             "created_at": now()}, m.dimension_type)
    attempt({"id": new_id(), "company_id": cid, "type_id": tid, "name": "Ops", "code": "D01",
             "frozen": False, "created_at": now()}, m.dimension_value)
    # A misshapen code on either table.
    attempt({"id": new_id(), "company_id": cid, "name": "Project", "code": "a b",
             "created_at": now()}, m.dimension_type)
    attempt({"id": new_id(), "company_id": cid, "type_id": tid, "name": "Ops", "code": "a b",
             "frozen": False, "created_at": now()}, m.dimension_value)
    # Eleven characters do not fit either column.
    attempt({"id": new_id(), "company_id": cid, "name": "Project", "code": "D0123456789",
             "created_at": now()}, m.dimension_type)
    attempt({"id": new_id(), "company_id": cid, "type_id": tid, "name": "Ops", "code": "D0123456789",
             "frozen": False, "created_at": now()}, m.dimension_value)
    # Rows without a code still coexist: NULL is never equal to NULL.
    with eng.begin() as conn:
        conn.execute(m.dimension_type.insert().values(
            id=new_id(), company_id=cid, name="Project", code=None, created_at=now()))
        conn.execute(m.dimension_value.insert().values(
            id=new_id(), company_id=cid, type_id=tid, name="Ops", code=None,
            frozen=False, created_at=now()))
    assert _rows(eng, m.dimension_type, name="Project")[0]["code"] is None
    assert _rows(eng, m.dimension_value, name="Ops")[0]["code"] is None


def test_the_offered_schema_carries_code_for_both_actions():
    """What the chat program shows the model: the code field, its text and its bound."""
    load_plugins()
    kind = REGISTRY.contracts["add_dimension_kind"].tool_schema()["function"]["parameters"]
    value = REGISTRY.contracts["add_dimension_value"].tool_schema()["function"]["parameters"]
    assert kind["properties"]["code"]["type"] == "string"
    assert kind["properties"]["code"]["description"] == (
        "A short code for sorting and display, e.g. DEPT. Leave empty for none.")
    assert kind["properties"]["code"]["maxLength"] == 10
    assert "code" not in kind["required"]
    assert value["properties"]["code"]["type"] == "string"
    assert value["properties"]["code"]["description"] == (
        "A short code for sorting and display, e.g. D02. Leave empty for none.")
    assert value["properties"]["code"]["maxLength"] == 10
    assert "code" not in value["required"]
