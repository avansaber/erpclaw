"""Name tag kinds and values, freeze values, and read tagged lines, all through the door on fresh made-up books.

The dimension actions never post: across every test only `approval`, `operation_outcome` (one row per approved card),
`dimension_type`, `dimension_value` and `audit_log` change for the dimension cards themselves. Journals are posted only
as the tagged-lines read's fixture, through `record_journal`.
"""
from __future__ import annotations

import re

import pytest
from sqlalchemy import select

from bookdiff import changes, snapshot
from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m

ALLOWED = {"approval", "operation_outcome", "dimension_type", "dimension_value", "audit_log"}
NOTHING_POSTED = {"text": "Nothing is posted.", "amount": None}


@pytest.fixture
def books():
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Tag Card Co", "currency": "USD",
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


def _name_kind(eng, owner, name="Department"):
    return _approve(eng, owner, "add_dimension_kind", {"name": name})


def _name_value(eng, owner, kind="Department", name="Sales"):
    return _approve(eng, owner, "add_dimension_value", {"kind": kind, "name": name})


def _journal(eng, owner, day, amount, debit_tags, credit_tags):
    return _approve(eng, owner, "record_journal", {
        "date": day, "memo": "Tagged",
        "lines": [{"account": "1100", "debit": amount, "credit": None, "dimensions": debit_tags},
                  {"account": "4100", "debit": None, "credit": amount, "dimensions": credit_tags}]})


def _row(eng, table, **where):
    with eng.connect() as conn:
        q = select(table)
        for column, value in where.items():
            q = q.where(table.c[column] == value)
        return dict(conn.execute(q).mappings().one())


def test_add_dimension_kind_card_approve_and_duplicates(books):
    eng, owner = books
    before = snapshot(eng)
    card = door.act(eng, "add_dimension_kind", {"name": "Department"}, owner)
    assert card["kind"] == "card", card
    assert card["title"] == "Name a tag kind"
    assert card["rows"] == [{"label": "Company", "value": "Tag Card Co", "amounts": []},
                            {"label": "Kind", "value": "Department", "amounts": []},
                            {"label": "Next", "value": "Name its values next with add_dimension_value.",
                             "amounts": []}]
    assert card["books"] == [NOTHING_POSTED]
    assert card["filled_in"] == []
    assert "business_date" not in card
    assert set(changes(before, snapshot(eng))) == {"approval"}
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == "Named the tag kind Department."
    assert posted["data"] == {"name": "Department", "code": None}
    assert posted["amounts"] == [] and posted["ledger"] == []
    assert _row(eng, m.dimension_type, name="Department")["name"] == "Department"
    diff = changes(before, snapshot(eng))
    assert set(diff) <= ALLOWED, diff
    assert len(diff["operation_outcome"]["added"]) == 1
    for said in ("Department", "department"):
        before = snapshot(eng)
        out = door.act(eng, "add_dimension_kind", {"name": said}, owner)
        assert out["kind"] == "refusal", out
        assert out["code"] == "dimension_kind_exists"
        assert out["text"] == f"There is already a tag kind called '{said}'."
        assert changes(before, snapshot(eng)) == {}


def test_add_dimension_value_card_unknown_and_duplicate(books):
    eng, owner = books
    _name_kind(eng, owner)
    before = snapshot(eng)
    card = door.act(eng, "add_dimension_value", {"kind": "Department", "name": "Sales"}, owner)
    assert card["kind"] == "card", card
    assert card["title"] == "Name a tag value"
    assert card["rows"] == [{"label": "Company", "value": "Tag Card Co", "amounts": []},
                            {"label": "Kind", "value": "Department", "amounts": []},
                            {"label": "Value", "value": "Sales", "amounts": []}]
    assert card["books"] == [NOTHING_POSTED]
    assert "business_date" not in card
    assert set(changes(before, snapshot(eng))) == {"approval"}
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == "Named the Department tag Sales."
    assert posted["data"] == {"kind": "Department", "name": "Sales", "code": None}
    assert _row(eng, m.dimension_value, name="Sales")["frozen"] is False
    diff = changes(before, snapshot(eng))
    assert set(diff) <= ALLOWED, diff
    assert len(diff["operation_outcome"]["added"]) == 1
    before = snapshot(eng)
    out = door.act(eng, "add_dimension_value", {"kind": "NoSuch", "name": "X"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "dimension_kind_unknown"
    assert out["text"] == "I can't find a tag kind called 'NoSuch'."
    assert [c["label"] for c in out["choices"]] == ["Department"]
    assert changes(before, snapshot(eng)) == {}
    for said in ("Sales", "sales"):
        before = snapshot(eng)
        out = door.act(eng, "add_dimension_value", {"kind": "Department", "name": said}, owner)
        assert out["kind"] == "refusal", out
        assert out["code"] == "dimension_value_exists"
        assert out["text"] == f"There is already a 'Department' tag called '{said}'."
        assert changes(before, snapshot(eng)) == {}


def test_freeze_value_freezes_postings_and_unfreeze_releases(books):
    eng, owner = books
    _name_kind(eng, owner)
    _name_value(eng, owner)
    before = snapshot(eng)
    card = door.act(eng, "freeze_dimension_value", {"kind": "Department", "value": "Sales"}, owner)
    assert card["kind"] == "card", card
    assert card["title"] == "Freeze a tag value"
    assert card["rows"] == [{"label": "Company", "value": "Tag Card Co", "amounts": []},
                            {"label": "Kind", "value": "Department", "amounts": []},
                            {"label": "Value", "value": "Sales", "amounts": []},
                            {"label": "Frozen", "value": "yes", "amounts": []},
                            {"label": "Note", "value": "Old postings keep their tags; only new postings are refused.",
                             "amounts": []}]
    assert card["books"] == [NOTHING_POSTED]
    assert set(changes(before, snapshot(eng))) == {"approval"}
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == "Froze the Department tag Sales. Old postings keep their tags."
    assert posted["data"] == {"kind": "Department", "value": "Sales", "frozen": True}
    assert _row(eng, m.dimension_value, name="Sales")["frozen"] is True
    diff = changes(before, snapshot(eng))
    assert set(diff) <= ALLOWED, diff
    assert len(diff["operation_outcome"]["added"]) == 1
    before = snapshot(eng)
    out = door.act(eng, "record_journal", {
        "date": "2026-10-15",
        "lines": [{"account": "1100", "debit": "10.00", "credit": None, "dimensions": {"Department": "Sales"}},
                  {"account": "4100", "debit": None, "credit": "10.00"}]}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "dimension_value_frozen"
    assert changes(before, snapshot(eng)) == {}
    card, posted = _approve(eng, owner, "freeze_dimension_value",
                            {"kind": "Department", "value": "Sales", "frozen": False})
    assert card["title"] == "Unfreeze a tag value"
    assert card["rows"][3] == {"label": "Frozen", "value": "no", "amounts": []}
    assert _row(eng, m.dimension_value, name="Sales")["frozen"] is False
    _, posted = _journal(eng, owner, "2026-10-15", "10.00", {"Department": "Sales"}, None)
    assert posted["data"]["number"].startswith("JE-2026-")


def test_list_dimensions_lists_values_with_frozen_flags(books):
    eng, owner = books
    _name_kind(eng, owner)
    _name_value(eng, owner, name="Sales")
    _name_value(eng, owner, name="Ops")
    _approve(eng, owner, "freeze_dimension_value", {"kind": "Department", "value": "Ops"})
    before = snapshot(eng)
    out = door.act(eng, "list_dimensions", {}, owner)
    assert out["kind"] == "read", out
    assert out["text"] == "Tag kinds: 1.\n  Department: Sales, Ops (frozen)"
    assert out["data"] == {"kinds": [{"name": "Department", "code": None,
                                      "values": [{"name": "Sales", "code": None, "frozen": False},
                                                 {"name": "Ops", "code": None, "frozen": True}]}]}
    assert out["amounts"] == []
    assert changes(before, snapshot(eng)) == {}
    out = door.act(eng, "list_dimensions", {"kind": "NoSuch"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "dimension_kind_unknown"
    assert [c["label"] for c in out["choices"]] == ["Department"]
    assert changes(before, snapshot(eng)) == {}


def _figures_in_order(text, figures):
    at = 0
    for figure in figures:
        found = re.compile(rf"(?<![\d.,]){re.escape(figure)}(?![\d]|[.,]\d)").search(text, at)
        assert found is not None, f"{figure} not found in order in {text!r}"
        at = found.end()


def test_list_tagged_lines_worked_example(books):
    eng, owner = books
    _name_kind(eng, owner)
    _name_value(eng, owner, name="Sales")
    _name_value(eng, owner, name="Ops")
    _, first = _journal(eng, owner, "2026-10-15", "500.00", {"Department": "Sales"}, {"Department": "Sales"})
    _, second = _journal(eng, owner, "2026-10-16", "300.00", {"Department": "Ops"}, {"Department": "Ops"})
    before = snapshot(eng)
    out = door.act(eng, "list_tagged_lines", {}, owner)
    assert out["kind"] == "read", out
    assert out["data"]["count"] == 4
    assert [(line["date"], line["voucher"], line["account"], line["debit"], line["credit"], line["tags"])
            for line in out["data"]["lines"]] == [
        ("2026-10-15", first["data"]["number"], "1100", "500.00", "0.00", "Department: Sales"),
        ("2026-10-15", first["data"]["number"], "4100", "0.00", "500.00", "Department: Sales"),
        ("2026-10-16", second["data"]["number"], "1100", "300.00", "0.00", "Department: Ops"),
        ("2026-10-16", second["data"]["number"], "4100", "0.00", "300.00", "Department: Ops")]
    assert [line["seq"] for line in out["data"]["lines"]] == [1, 1, 2, 2]
    # debit less credit over income and cost accounts: the 4100 credits; the 1100 lines stand on a line of their own
    assert (out["data"]["debit"], out["data"]["credit"], out["data"]["net"]) == ("0.00", "800.00", "-800.00")
    assert out["data"]["other_accounts"] == {"count": 2, "net": "800.00"}
    rows = out["text"].split("\n")
    assert rows[0] == "Tagged lines: 4." and len(rows) == 7
    assert rows[-2] == "  Lines on other accounts: 800.00, not in the total"
    assert rows[-1] == "  Total: -800.00, debits less credits"
    assert out["amounts"] == [{"what": "row", "of": "other accounts", "value": "800.00", "currency": "USD"},
                              {"what": "value", "of": None, "value": "-800.00", "currency": "USD"}]
    _figures_in_order(out["text"], ["800.00", "-800.00"])
    out = door.act(eng, "list_tagged_lines", {"kind": "Department", "value": "Sales"}, owner)
    assert out["kind"] == "read", out
    assert out["data"]["count"] == 2
    assert out["text"].split("\n")[-1] == "  Total: -500.00, debits less credits"
    assert out["amounts"][-1] == {"what": "value", "of": None, "value": "-500.00", "currency": "USD"}
    grouped = door.act(eng, "list_tagged_lines", {"group_by": "kind"}, owner)
    assert grouped["kind"] == "read", grouped
    assert grouped["text"] == ("Tagged lines: 4. By tag value:\n  Sales: -500.00\n  Ops: -300.00\n"
                               "  Lines on other accounts: 800.00, not in the total\n"
                               "  Total: -800.00, debits less credits")
    assert grouped["amounts"] == [
        {"what": "row", "of": "Sales", "value": "-500.00", "currency": "USD"},
        {"what": "row", "of": "Ops", "value": "-300.00", "currency": "USD"},
        {"what": "row", "of": "other accounts", "value": "800.00", "currency": "USD"},
        {"what": "value", "of": None, "value": "-800.00", "currency": "USD"}]
    _figures_in_order(grouped["text"], ["-500.00", "-300.00", "800.00", "-800.00"])
    assert grouped["data"]["groups"] == [{"value": "Sales", "debit": "0.00", "credit": "500.00", "net": "-500.00"},
                                         {"value": "Ops", "debit": "0.00", "credit": "300.00", "net": "-300.00"}]
    assert len(grouped["data"]["lines"]) == 4
    day = door.act(eng, "list_tagged_lines", {"from": "2026-10-16", "to": "2026-10-16"}, owner)
    assert day["kind"] == "read", day
    assert day["data"]["count"] == 2
    assert day["text"].split("\n")[-1] == "  Total: -300.00, debits less credits"
    assert day["amounts"][-1] == {"what": "value", "of": None, "value": "-300.00", "currency": "USD"}
    legs = door.act(eng, "list_tagged_lines", {"account": "1100"}, owner)
    assert legs["kind"] == "read", legs
    assert legs["data"]["count"] == 2
    # with an account in the question, that account only: its debits less credits
    assert legs["text"].split("\n")[-1] == "  Total: 800.00, debits less credits"
    assert "other accounts" not in legs["text"]
    assert legs["amounts"] == [{"what": "value", "of": None, "value": "800.00", "currency": "USD"}]
    assert legs["data"]["net"] == "800.00"
    assert legs["data"]["credit"] == "0.00"
    out = door.act(eng, "list_tagged_lines", {"value": "Sales"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "dimension_kind_missing"
    assert out["text"] == "Name the tag kind too."
    assert changes(before, snapshot(eng)) == {}


def test_list_tagged_lines_is_debit_less_credit_and_follows_an_undo(books):
    """40.00 of rent on Elm, undone, then on Oak: Elm 0.00, Oak 40.00, in total 40.00 (not 80.00)."""
    eng, owner = books
    _name_kind(eng, owner, "Property")
    _name_value(eng, owner, kind="Property", name="Elm")
    _name_value(eng, owner, kind="Property", name="Oak")

    def rent(day, tag, bank_tag=None):
        return _approve(eng, owner, "record_journal", {
            "date": day, "memo": "Rent",
            "lines": [{"account": "6100", "debit": "40.00", "credit": None, "dimensions": {"Property": tag}},
                      {"account": "1100", "debit": None, "credit": "40.00",
                       "dimensions": {"Property": bank_tag} if bank_tag else None}]})

    _, first = rent("2026-10-15", "Elm")
    _approve(eng, owner, "reverse_journal", {"journal": first["data"]["number"], "date": "2026-10-16"})
    rent("2026-10-17", "Oak")
    out = door.act(eng, "list_tagged_lines", {"group_by": "kind"}, owner)
    assert out["kind"] == "read", out
    assert out["text"] == ("Tagged lines: 3. By tag value:\n  Elm: 0.00\n  Oak: 40.00\n"
                           "  Total: 40.00, debits less credits")
    assert [(g["value"], g["net"]) for g in out["data"]["groups"]] == [("Elm", "0.00"), ("Oak", "40.00")]
    assert [(a["what"], a["of"], a["value"]) for a in out["amounts"]] == [
        ("row", "Elm", "0.00"), ("row", "Oak", "40.00"), ("value", None, "40.00")]
    flat = door.act(eng, "list_tagged_lines", {}, owner)
    assert flat["data"]["net"] == "40.00"
    assert flat["text"].split("\n")[-1] == "  Total: 40.00, debits less credits"


def test_list_tagged_lines_names_tagged_lines_on_other_accounts_apart(books):
    """A journal that tags both sides gives 40.00 on the cost, and the bank line stands on a line of its own."""
    eng, owner = books
    _name_kind(eng, owner, "Property")
    _name_value(eng, owner, kind="Property", name="Oak")
    _approve(eng, owner, "record_journal", {
        "date": "2026-10-15", "memo": "Repairs",
        "lines": [{"account": "6300", "debit": "40.00", "credit": None, "dimensions": {"Property": "Oak"}},
                  {"account": "1100", "debit": None, "credit": "40.00", "dimensions": {"Property": "Oak"}}]})
    out = door.act(eng, "list_tagged_lines", {"group_by": "kind"}, owner)
    assert out["text"] == ("Tagged lines: 2. By tag value:\n  Oak: 40.00\n"
                           "  Lines on other accounts: -40.00, not in the total\n"
                           "  Total: 40.00, debits less credits")
    assert out["data"]["other_accounts"] == {"count": 1, "net": "-40.00"}
    only = door.act(eng, "list_tagged_lines", {"account": "1100", "group_by": "kind"}, owner)
    assert only["text"] == "Tagged lines: 1. By tag value:\n  Oak: -40.00\n  Total: -40.00, debits less credits"
