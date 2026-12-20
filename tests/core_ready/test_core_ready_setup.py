"""Set-up is ready for the model. Filled-in lines, currency as a code, books_start."""
from datetime import date

import pytest
from sqlalchemy import select

from conftest import file_books

from erpclaw_core import approvals
from erpclaw_core import models as m
from erpclaw_core.administration import ensure_owner
from erpclaw_core.common import Refusal, company_ctx, new_id, now
from erpclaw_core.contracts import Card
from erpclaw_core.core_contracts import SetUpCompany, _default_time_zone
from erpclaw_core.plugins import REGISTRY
from erpclaw_core import setup as setup_mod
from erpclaw_core.setup import _chart

import sys
sys.path.insert(0, "tests")
from bookdiff import changes, snapshot


def pending_company(engine):
    from erpclaw_core.setup import _chart
    from erpclaw_core.administration import ensure_owner
    from erpclaw_core.common import new_id, now
    with engine.begin() as conn:
        cid = new_id()
        conn.execute(m.company.insert().values(id=cid, name=None, functional_currency=None,
            fiscal_year_start_month=None, date_order=None, status="pending", created_at=now()))
        _chart(conn, cid)
        ensure_owner(conn, cid)
    return cid


def propose(engine, company_id, fields):
    return approvals.propose(engine, REGISTRY.contracts["set_up_company"], fields, company_id=company_id)


def filled_map(card):
    return {e["field"]: e for e in card.get("filled_in", [])}


def test_setup_minimal_card_lists_four_filled_in(engine):
    cid = pending_company(engine)
    before = snapshot(engine)
    card = propose(engine, cid, {"name": "Loomline Tees", "currency": "USD"})
    assert card.status == "card", (card.status, card.text)
    got = filled_map(card.card)
    assert set(got) == {"fiscal_year_start_month", "date_order", "time_zone", "books_start"}
    assert got["fiscal_year_start_month"]["value"] == "1"
    assert got["fiscal_year_start_month"]["why"] == "standard"
    assert got["date_order"]["value"] == "MDY"
    assert got["date_order"]["why"] == "standard"
    assert got["time_zone"]["value"] == _default_time_zone()
    assert got["time_zone"]["why"] == "computer"
    assert got["books_start"]["why"] == "today"
    # one plain sentence each: exactly one full stop
    for e in got.values():
        assert isinstance(e["text"], str) and e["text"].count(".") == 1, e
    # Only the approval table gains a row
    diff = changes(before, snapshot(engine))
    assert set(diff) == {"approval"}, diff
    assert len(diff["approval"]["added"]) == 1
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    with engine.connect() as conn:
        row = conn.execute(select(m.company).where(m.company.c.id == cid)).mappings().one()
        assert (row["status"], row["name"], row["functional_currency"]) == ("ready", "Loomline Tees", "USD")
        assert row["fiscal_year_start_month"] == 1
        assert row["date_order"] == "MDY"
        periods = conn.execute(select(m.fiscal_period.c.id).where(
            m.fiscal_period.c.company_id == cid)).all()
        assert len(periods) == 24


def test_setup_books_start_in_future_is_refused(engine):
    cid = pending_company(engine)
    with engine.connect() as conn:
        from erpclaw_core.common import company_ctx as _ctx
        # today in UTC under the pinned test date
        today = _ctx(conn, company_id=cid).today
    future = (today.toordinal() + 1)
    from datetime import date as _date
    future_iso = _date.fromordinal(future).isoformat()
    with pytest.raises(Refusal) as e:
        propose(engine, cid, {"name": "Future Co", "currency": "USD", "books_start": future_iso})
    assert e.value.code == "future_date"


def test_setup_books_start_two_years_back_opens_every_year(engine):
    cid = pending_company(engine)
    with engine.connect() as conn:
        from erpclaw_core.common import company_ctx as _ctx
        today = _ctx(conn, company_id=cid).today
    books_start = date(today.year - 2, 5, 17)
    before = snapshot(engine)
    card = propose(engine, cid, {"name": "Old Co", "currency": "USD", "books_start": books_start.isoformat(),
                                "fiscal_year_start_month": 1, "date_order": "MDY", "time_zone": "UTC"})
    assert card.status == "card", (card.status, card.text)
    # books_start was sent, so it is not filled in
    assert "books_start" not in filled_map(card.card)
    diff = changes(before, snapshot(engine))
    assert set(diff) == {"approval"}, diff
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    with engine.connect() as conn:
        labels = sorted(conn.execute(select(m.fiscal_year.c.label).where(
            m.fiscal_year.c.company_id == cid)).scalars())
        assert labels == list(range(books_start.year, today.year + 2))
        periods = conn.execute(select(m.fiscal_period.c.id).where(
            m.fiscal_year.c.company_id == cid)).all() if False else conn.execute(
            select(m.fiscal_period.c.id).where(m.fiscal_period.c.company_id == cid)).all()
        assert len(periods) == len(labels) * 12
        ctx = company_ctx(conn, company_id=cid)
    with engine.connect() as conn:
        ctx = company_ctx(conn, company_id=cid)
        assert setup_mod.books_start(ctx) == books_start


def test_setup_books_start_getter_falls_back_to_first_year(engine):
    # books made by create_company carry no set_up_company audit row
    engine = file_books(engine)
    cid = setup_mod.create_company(engine, "Legacy Co")
    with engine.connect() as conn:
        ctx = company_ctx(conn, company_id=cid)
        first = conn.execute(select(m.fiscal_year.c.start_date).where(
            m.fiscal_year.c.company_id == cid).order_by(m.fiscal_year.c.label).limit(1)).scalar_one()
        assert setup_mod.books_start(ctx) == first


def test_setup_missing_currency_has_code_choices(engine):
    cid = pending_company(engine)
    with pytest.raises(Refusal) as e:
        propose(engine, cid, {"name": "No Currency Co"})
    assert e.value.code == "setup_currency_missing"
    assert e.value.data.get("field") == "currency"
    choices = e.value.data.get("choices", [])
    with engine.connect() as conn:
        expected = sorted(conn.execute(select(m.currency.c.code)).scalars())
    assert [c["ref"] for c in choices] == expected
    assert len(expected) > 100
    for code in ("CAD", "CHF", "EUR", "GBP", "JPY", "USD"):
        assert code in expected


def test_setup_unsupported_currency_is_refused(engine):
    cid = pending_company(engine)
    with pytest.raises(Refusal) as e:
        propose(engine, cid, {"name": "Unknown Co", "currency": "XX"})
    assert e.value.code == "currency_not_supported"
    assert e.value.message == "ERPClaw cannot keep books in XX."
    choices = e.value.data.get("choices", [])
    with engine.connect() as conn:
        expected = sorted(conn.execute(select(m.currency.c.code)).scalars())
    assert [c["ref"] for c in choices] == expected


def test_setup_missing_name_is_refused(engine):
    cid = pending_company(engine)
    with pytest.raises(Refusal) as e:
        propose(engine, cid, {"currency": "USD"})
    assert e.value.code == "setup_name_missing"
    assert e.value.data.get("field") == "name"
    assert not e.value.data.get("choices")


def test_setup_tool_schema_shows_typed_fields(engine):
    schema = REGISTRY.contracts["set_up_company"].tool_schema()
    props = schema["function"]["parameters"]["properties"]
    assert set(("name", "currency", "fiscal_year_start_month", "date_order", "time_zone", "books_start")) <= set(props)
    required = schema["function"]["parameters"].get("required", [])
    assert "name" not in required and "currency" not in required
    assert "EUR" in props["currency"]["description"]


def test_setup_card_writes_only_approval_row(engine):
    cid = pending_company(engine)
    before = snapshot(engine)
    card = propose(engine, cid, {"name": "Only Approval Co", "currency": "USD", "time_zone": "UTC",
                                "fiscal_year_start_month": 1, "date_order": "MDY",
                                "books_start": "2026-10-26"})
    assert card.status == "card", (card.status, card.text)
    diff = changes(before, snapshot(engine))
    assert set(diff) == {"approval"}, diff
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)


def test_contract_card_carries_filled_in_only_when_present():
    c = Card("t", [], [], [], "", "USD", [])
    assert "filled_in" not in c.as_dict()
    from erpclaw_core.contracts import Shown
    sh = Shown("USD")
    sh.title("t")
    sh.filled("books_start", "2026-10-26", "today", "2026-10-26: you did not send books_start, so today is used.")
    assert sh.card().as_dict()["filled_in"] == [
        {"field": "books_start", "value": "2026-10-26", "why": "today",
         "text": "2026-10-26: you did not send books_start, so today is used."}]
