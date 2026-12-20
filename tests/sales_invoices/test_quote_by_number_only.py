"""A quote is found by its number only, never by its internal row id.

`find_estimate` matched the owner's words against the quote's internal row id
too (`or r["id"] == said.strip()`), which rule 3 forbids: the model never
supplies an id. After the fix the words match a quote's number or its number
tail only; a word equal to an internal id is `estimate_unknown`, with the
newest quotes as choices (rule 8). The one caller that holds a real internal
id, the conversion's `mark_ordered`, keeps working through a lookup by id that
only code uses.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from erpclaw_core import db, door, setup
from erpclaw_core.common import Refusal, company_ctx, new_id, now
from erpclaw_core.plugins import call_service
from erpclaw_sales import tables as t
from erpclaw_sales_quotes import tables as q

from conftest import drop_everything, empty_books

# A stand-in internal row id that fits the action field (max 30), so the id
# reaches the lookup through the door. Real ids are 36-character UUIDs, which
# the field itself refuses; the lookup must resolve neither.
SHORT_ID = "short-row-id"


def _play(eng, owner, action, fields, day, monkeypatch):
    """One approved card on the given business day."""
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


@pytest.fixture
def books(monkeypatch):
    """Stark Manufacturing in USD, two customers, two service items (refit at 2000.00, Copper Wire at 28.00),
    so the first quote is EST-2026-00001. Today is 2026-11-17."""
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _play(eng, owner, "set_up_company",
              {"name": "Stark Manufacturing", "currency": "USD", "fiscal_year_start_month": 1,
               "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"},
              "2025-01-01", monkeypatch)
        for name in ("Bright Dental", "Hooli"):
            _play(eng, owner, "add_customer", {"name": name}, "2025-01-01", monkeypatch)
        for name, price in (("refit", "2000.00"), ("Copper Wire", "28.00")):
            _play(eng, owner, "add_item",
                  {"name": name, "price": price, "unit": "each", "kind": "service"},
                  "2025-01-01", monkeypatch)
        monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-17")
        assert door.books_marked(eng) is True
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _quote(eng, owner, monkeypatch):
    return _play(eng, owner, "create_estimate",
                 {"customer": "Bright Dental", "items": [{"item": "refit", "quantity": "1"}]},
                 "2026-11-17", monkeypatch)["data"]["number"]


def _estimate(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(q.estimate).where(
            q.estimate.c.number == number)).mappings().one())


def _insert_short_id_quote(eng, short_id, number):
    """A second quote with the given internal row id and number, stored past the code with one line copied
    from the first quote (a line is never edited, so the id cannot be renamed onto it)."""
    first = _estimate(eng, "EST-2026-00001")
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        line = dict(conn.execute(select(q.estimate_line).where(
            q.estimate_line.c.estimate_id == first["id"])).mappings().one())
        conn.execute(q.estimate.insert().values(
            id=short_id, company_id=ctx.company_id, number=number, customer_id=first["customer_id"],
            posting_date=first["posting_date"], valid_till=first["valid_till"], currency=first["currency"],
            total=first["total"], status="open", operation_key=new_id(), created_at=now()))
        conn.execute(q.estimate_line.insert().values(
            id=new_id(), company_id=ctx.company_id, estimate_id=short_id, currency=line["currency"],
            line_no=1, item_id=line["item_id"], quantity=line["quantity"], rate=line["rate"],
            amount=line["amount"]))


def test_internal_id_finds_nothing_through_the_quote_actions(books, monkeypatch):
    eng, owner = books
    first = _quote(eng, owner, monkeypatch)
    second = "EST-2026-00002"
    _insert_short_id_quote(eng, SHORT_ID, second)
    assert _estimate(eng, second)["id"] == SHORT_ID
    want = [{"label": n, "fields": {"estimate": n}} for n in (second, first)]  # newest first
    for action, fields in (("get_estimate", {"estimate": SHORT_ID}),
                           ("change_estimate", {"estimate": SHORT_ID, "notes": "late"})):
        refused = door.act(eng, action, fields, owner)
        assert refused["kind"] == "refusal", (action, refused)
        assert refused["code"] == "estimate_unknown", (action, refused)
        assert refused["field"] == "estimate", (action, refused)
        assert refused["choices"] == want, (action, refused)
        assert f"can't find estimate '{SHORT_ID}'" in refused["text"], (action, refused)


def test_real_internal_id_is_refused_through_the_quote_action(books, monkeypatch):
    eng, owner = books
    number = _quote(eng, owner, monkeypatch)
    est_id = _estimate(eng, number)["id"]
    assert len(est_id) > 30  # a real internal row id never fits the number field
    refused = door.act(eng, "get_estimate", {"estimate": est_id}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "invalid_field", refused


def test_internal_id_finds_nothing_through_get_estimate(books, monkeypatch):
    eng, owner = books
    number = _quote(eng, owner, monkeypatch)
    est_id = _estimate(eng, number)["id"]
    with eng.connect() as conn:
        with pytest.raises(Refusal) as caught:
            call_service(company_ctx(conn), "sales", "sales_quotes.get_estimate",
                         {"estimate_id": est_id})
    assert caught.value.code == "estimate_unknown"
    assert caught.value.options == [number]
    assert caught.value.data["field"] == "estimate"
    assert caught.value.data["choices"] == [{"label": number, "ref": {"estimate": number}}]
    assert f"can't find estimate '{est_id}'" in caught.value.message


def test_code_holding_the_internal_id_asks_for_it_by_id(books, monkeypatch):
    """A stored row (a deposit, a file) holds the internal id: it resolves only when the caller says so."""
    eng, owner = books
    number = _quote(eng, owner, monkeypatch)
    est_id = _estimate(eng, number)["id"]
    with eng.connect() as conn:
        got = call_service(company_ctx(conn), "sales", "sales_quotes.get_estimate",
                           {"estimate_id": est_id, "by_row_id": True})
    assert (got["number"], got["id"]) == (number, est_id)


def test_number_and_tail_still_find_the_quote(books, monkeypatch):
    eng, owner = books
    number = _quote(eng, owner, monkeypatch)
    for said in (number, "00001", "1", number.lower()):
        out = door.act(eng, "get_estimate", {"estimate": said}, owner)
        assert out["kind"] == "read", (said, out)
        assert out["data"]["number"] == number, (said, out)
    with eng.connect() as conn:
        for said in (number, "1"):
            got = call_service(company_ctx(conn), "sales", "sales_quotes.get_estimate",
                               {"estimate_id": said})
            assert got["number"] == number and got["id"] == _estimate(eng, number)["id"], said


def test_convert_still_marks_the_quote_ordered(books, monkeypatch):
    eng, owner = books
    number = _quote(eng, owner, monkeypatch)
    posted = _play(eng, owner, "convert_estimate", {"estimate": number}, "2026-11-20", monkeypatch)
    inv_number = posted["data"]["number"]
    with eng.connect() as conn:
        inv = dict(conn.execute(select(t.invoice).where(
            t.invoice.c.number == inv_number)).mappings().one())
    est = _estimate(eng, number)
    assert (est["status"], est["converted_invoice_id"]) == ("ordered", inv["id"])
    with eng.connect() as conn:
        rows = conn.execute(select(q.conversion).where(
            q.conversion.c.estimate_id == est["id"])).mappings().all()
    assert [(dict(r)["estimate_id"], dict(r)["invoice_id"]) for r in rows] == [(est["id"], inv["id"])]
