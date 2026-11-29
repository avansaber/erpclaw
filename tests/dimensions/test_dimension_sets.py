"""Tagged ledger lines: one set row per tag set by digest, refusals, reversals, and the journal proof through the door.

Kinds and values are inserted directly into the tables in the fixture; the card actions arrive later. No test
hardcodes a digest or an id: tests assert row identity plus `dimension_set_holds`.
"""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from bookdiff import changes, snapshot
from conftest import drop_everything, empty_books
from erpclaw_core import db, door, ledger, setup
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx, new_id, now

D = date(2026, 10, 1)

KINDS = {"Department": ["Sales", "Ops"], "Project": ["Harbor"], "Fund": ["General"], "Location": ["Oslo"],
         "Region": ["North"], "Channel": ["Retail"]}
FROZEN = {("Department", "Ops")}


@pytest.fixture
def books():
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Tag Test Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        with eng.begin() as conn:
            cid = conn.execute(select(m.company.c.id)).scalar_one()
            for kind, values in KINDS.items():
                tid = new_id()
                conn.execute(m.dimension_type.insert().values(
                    id=tid, company_id=cid, name=kind, created_at=now()))
                for value in values:
                    conn.execute(m.dimension_value.insert().values(
                        id=new_id(), company_id=cid, type_id=tid, name=value,
                        frozen=(kind, value) in FROZEN, created_at=now()))
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _counts(conn):
    return tuple(conn.execute(select(func.count()).select_from(t)).scalar_one()
                 for t in (m.posting, m.ledger_entry, m.dimension_set))


def _journal(ctx, debit_tags=None, credit_tags=None, amount="500.00", day=D):
    bank, sales = (ledger.account_by_number(ctx, n)["id"] for n in ("1100", "4100"))
    return ledger.post(ctx, day, "journal", new_id(),
                       [ledger.Line(bank, debit=Decimal(amount), dimensions=debit_tags),
                        ledger.Line(sales, credit=Decimal(amount), dimensions=credit_tags)])


def _entries(conn, posting_id):
    return conn.execute(select(m.ledger_entry).where(m.ledger_entry.c.posting_id == posting_id)
                        .order_by(m.ledger_entry.c.line_no)).mappings().all()


def _value_id(conn, company_id, name):
    return conn.execute(select(m.dimension_value.c.id).where(
        m.dimension_value.c.company_id == company_id, m.dimension_value.c.name == name)).scalar_one()


def test_the_worked_example_shares_one_set(books):
    eng, _ = books
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        r = _journal(ctx, {"Department": "Sales"}, {"Department": "Sales"})
        rows = _entries(conn, r.posting_id)
        sets = conn.execute(select(m.dimension_set)).mappings().all()
        assert len(sets) == 1
        assert [e["dimension_set_id"] for e in rows] == [sets[0]["id"], sets[0]["id"]]
        assert json.loads(sets[0]["content"]) == {"Department": _value_id(conn, ctx.company_id, "Sales")}
        assert ledger.dimension_set_holds(sets[0]["content"], sets[0]["digest"])
        assert ledger.verify_chain(conn, ctx.company_id) is None
        assert sum((e["functional_debit"] for e in rows), Decimal("0")) == Decimal("500.00")
        assert sum((e["functional_credit"] for e in rows), Decimal("0")) == Decimal("500.00")


def test_same_tags_share_one_row_across_key_order_and_time(books):
    eng, _ = books
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        a = {"Department": "Sales", "Project": "Harbor"}
        b = {"Project": "Harbor", "Department": "Sales"}
        ids = [_journal(ctx, tags, tags, day=day).posting_id
               for tags, day in ((a, date(2026, 10, 1)), (b, date(2026, 10, 2)), (a, date(2026, 10, 3)))]
        assert conn.execute(select(func.count()).select_from(m.dimension_set)).scalar_one() == 1
        named = {e["dimension_set_id"] for pid in ids for e in _entries(conn, pid)}
        assert len(named) == 1 and None not in named
        _journal(ctx, {"Fund": "General"}, {"Fund": "General"}, day=date(2026, 10, 4))
        assert conn.execute(select(func.count()).select_from(m.dimension_set)).scalar_one() == 2
        assert ledger.verify_chain(conn, ctx.company_id) is None


@pytest.mark.parametrize("tags,code,text", [
    ({"NoSuchKind": "Sales"}, "dimension_kind_unknown", "I can't find a tag kind called 'NoSuchKind'."),
    ({"Department": "NoSuchValue"}, "dimension_value_unknown",
     "I can't find a 'Department' tag called 'NoSuchValue'."),
    ({"Department": "Ops"}, "dimension_value_frozen", "'Ops' (Department) is frozen; no new posting can use it."),
])
@pytest.mark.parametrize("path", ["check", "post"])
def test_bad_tags_refuse_and_change_nothing(books, tags, code, text, path):
    eng, _ = books
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        bank, sales = (ledger.account_by_number(ctx, n)["id"] for n in ("1100", "4100"))
        before = _counts(conn)
        lines = [ledger.Line(bank, debit=Decimal("10.00"), dimensions=tags),
                 ledger.Line(sales, credit=Decimal("10.00"))]
        call = ledger.check_post if path == "check" else ledger.post
        with pytest.raises(Refusal) as exc:
            call(ctx, D, "journal", new_id(), lines)
        assert exc.value.code == code
        assert exc.value.message == text
        if code == "dimension_kind_unknown":
            assert exc.value.options == sorted(KINDS)
        if code == "dimension_value_unknown":
            assert exc.value.options == ["Sales"]  # the frozen Ops is hidden from choices
        assert _counts(conn) == before
        conn.rollback()


def test_ambiguous_kind_and_value_refuse_with_their_matches(books):
    eng, _ = books
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        conn.execute(m.dimension_type.insert().values(
            id=new_id(), company_id=ctx.company_id, name="department", created_at=now()))
        dept = conn.execute(select(m.dimension_type).where(
            m.dimension_type.c.company_id == ctx.company_id,
            m.dimension_type.c.name == "Department")).mappings().one()
        conn.execute(m.dimension_value.insert().values(
            id=new_id(), company_id=ctx.company_id, type_id=dept["id"], name="sales",
            frozen=False, created_at=now()))
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        bank, sales = (ledger.account_by_number(ctx, n)["id"] for n in ("1100", "4100"))
        before = _counts(conn)
        lines = [ledger.Line(bank, debit=Decimal("10.00"), dimensions={"DEPARTMENT": "Sales"}),
                 ledger.Line(sales, credit=Decimal("10.00"))]
        with pytest.raises(Refusal) as exc:
            ledger.check_post(ctx, D, "journal", new_id(), lines)
        assert exc.value.code == "dimension_kind_ambiguous"
        assert exc.value.message == "More than one tag kind matches 'DEPARTMENT': Department, department. Which one?"
        assert exc.value.options == ["Department", "department"]
        lines[0].dimensions = {"Department": "SALES"}
        with pytest.raises(Refusal) as exc:
            ledger.check_post(ctx, D, "journal", new_id(), lines)
        assert exc.value.code == "dimension_value_ambiguous"
        assert exc.value.message == "More than one 'Department' tag matches 'SALES': Sales, sales. Which one?"
        assert exc.value.options == ["Sales", "sales"]
        assert _counts(conn) == before
        conn.rollback()


def test_six_tags_refuse_and_five_pass(books):
    eng, _ = books
    six = {"Department": "Sales", "Project": "Harbor", "Fund": "General", "Location": "Oslo", "Region": "North",
           "Channel": "Retail"}
    five = {k: six[k] for k in list(six)[:5]}
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        bank, sales = (ledger.account_by_number(ctx, n)["id"] for n in ("1100", "4100"))
        before = _counts(conn)
        lines = [ledger.Line(bank, debit=Decimal("10.00"), dimensions=six),
                 ledger.Line(sales, credit=Decimal("10.00"))]
        with pytest.raises(Refusal) as exc:
            ledger.check_post(ctx, D, "journal", new_id(), lines)
        assert (exc.value.code, exc.value.message) == ("too_many_dimensions", "A ledger line carries at most 5 tags.")
        with pytest.raises(Refusal) as exc:
            ledger.post(ctx, D, "journal", new_id(), lines)
        assert exc.value.code == "too_many_dimensions"
        assert _counts(conn) == before
        conn.rollback()
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        r = _journal(ctx, five, five)
        rows = _entries(conn, r.posting_id)
        assert conn.execute(select(func.count()).select_from(m.dimension_set)).scalar_one() == 1
        assert rows[0]["dimension_set_id"] == rows[1]["dimension_set_id"] is not None
        content = conn.execute(select(m.dimension_set.c.content).where(
            m.dimension_set.c.id == rows[0]["dimension_set_id"])).scalar_one()
        assert len(json.loads(content)) == 5
        assert ledger.verify_chain(conn, ctx.company_id) is None


def test_reversal_carries_each_lines_set(books):
    eng, _ = books
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        r = _journal(ctx, {"Department": "Sales"}, {"Project": "Harbor"})
        rev = ledger.reverse(ctx, r.posting_id, date(2026, 10, 5))
        orig = {e["line_no"]: e["dimension_set_id"] for e in _entries(conn, r.posting_id)}
        mirror = {e["line_no"]: e["dimension_set_id"] for e in _entries(conn, rev.posting_id)}
        assert mirror == orig
        assert len(set(mirror.values())) == 2 and None not in mirror.values()
        assert conn.execute(select(func.count()).select_from(m.dimension_set)).scalar_one() == 2
        assert ledger.verify_chain(conn, ctx.company_id) is None


def test_untagged_lines_store_null(books):
    eng, _ = books
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        rows = _entries(conn, _journal(ctx, {"Department": "Sales"}, None).posting_id)
        assert rows[0]["dimension_set_id"] is not None
        assert rows[1]["dimension_set_id"] is None
        rows = _entries(conn, _journal(ctx).posting_id)
        assert [e["dimension_set_id"] for e in rows] == [None, None]
        rows = _entries(conn, _journal(ctx, {}, {}).posting_id)
        assert [e["dimension_set_id"] for e in rows] == [None, None]
        assert conn.execute(select(func.count()).select_from(m.dimension_set)).scalar_one() == 1
        assert ledger.verify_chain(conn, ctx.company_id) is None


def test_tagged_journal_through_the_door(books):
    eng, owner = books
    before = snapshot(eng)
    card = door.act(eng, "record_journal", {
        "date": "2026-10-01", "memo": "Tagged",
        "lines": [{"account": "1100", "debit": "500.00", "credit": None,
                   "dimensions": {"Project": "Harbor", "Department": "Sales"}},
                  {"account": "4100", "debit": None, "credit": "500.00"}]}, owner)
    assert card["kind"] == "card", card
    journal_lines = [row for row in card["rows"] if row["label"] == "Line"]
    assert [row["value"] for row in journal_lines] == [
        "Debit 500.00 on 1100 Bank; tags Department: Sales, Project: Harbor",
        "Credit 500.00 on 4100 Sales"]
    assert card["books"] == [
        {"text": "Bank (1100) +500.00", "amount": "500.00"},
        {"text": "Sales (4100) +500.00", "amount": "500.00"}]
    diff = changes(before, snapshot(eng))
    assert set(diff) == {"approval"}, diff
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        pid = conn.execute(select(m.posting.c.id).where(
            m.posting.c.company_id == ctx.company_id,
            m.posting.c.voucher_id == posted["data"]["number"])).scalar_one()
        rows = _entries(conn, pid)
        assert rows[0]["dimension_set_id"] is not None
        assert rows[1]["dimension_set_id"] is None
        assert conn.execute(select(func.count()).select_from(m.dimension_set)).scalar_one() == 1
        assert ledger.verify_chain(conn, ctx.company_id) is None


def test_unknown_value_refuses_through_the_door_with_choices(books):
    eng, owner = books
    with eng.connect() as conn:
        before = _counts(conn)
        approvals = conn.execute(select(func.count()).select_from(m.approval)).scalar_one()
    out = door.act(eng, "record_journal", {
        "date": "2026-10-01",
        "lines": [{"account": "1100", "debit": "500.00", "credit": None,
                   "dimensions": {"Department": "NoSuch"}},
                  {"account": "4100", "debit": None, "credit": "500.00"}]}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "dimension_value_unknown"
    assert out["text"] == "I can't find a 'Department' tag called 'NoSuch'."
    assert [c["label"] for c in out["choices"]] == ["Sales"]
    assert out["field"] == "lines.0.dimensions"
    with eng.connect() as conn:
        assert _counts(conn) == before
        assert conn.execute(select(func.count()).select_from(m.approval)).scalar_one() == approvals
