"""Aged receivables: per invoice what is owed, bucketed by lateness."""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import door, ledger
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id, now
from erpclaw_core.masters import create_item, create_party


@pytest.fixture
def fresh():
    from conftest import drop_everything, empty_books
    from erpclaw_core.db import mark_demo
    from erpclaw_core.setup import create_company

    eng = empty_books()
    create_company(eng, "Test Co")
    mark_demo(eng)
    yield eng
    drop_everything(eng)
    eng.dispose()


def _owner(engine):
    return door.person(engine)


def _ensure_customer(engine, name):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        pid = ctx.conn.execute(
            select(m.party.c.id).where(
                m.party.c.company_id == ctx.company_id,
                m.party.c.kind == "customer",
                m.party.c.name == name,
            )
        ).scalar_one_or_none()
        if pid is None:
            pid = create_party(ctx, "customer", name)
        return pid


def _ensure_item(engine, name, price):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        iid = ctx.conn.execute(
            select(m.item.c.id).where(
                m.item.c.company_id == ctx.company_id, m.item.c.name == name
            )
        ).scalar_one_or_none()
        if iid is None:
            iid = create_item(ctx, name, Decimal(price))
        return iid


def _direct_invoice(engine, *, customer, posting_date, due_date, total, number):
    """A submitted invoice with controlled dates: draft row, ledger posting, submit.

    Only for ageing fixtures the door cannot date (its invoices post at today).
    """
    from erpclaw_sales.tables import invoice as inv_table

    with engine.begin() as conn:
        ctx = company_ctx(conn)
        pid = ctx.conn.execute(
            select(m.party.c.id).where(
                m.party.c.company_id == ctx.company_id,
                m.party.c.kind == "customer",
                m.party.c.name == customer,
            )
        ).scalar_one_or_none()
        if pid is None:
            pid = create_party(ctx, "customer", customer)
        inv_id = new_id()
        total_d = Decimal(total)
        ctx.conn.execute(
            inv_table.insert().values(
                id=inv_id,
                company_id=ctx.company_id,
                number=number,
                customer_id=pid,
                posting_date=posting_date,
                due_date=due_date,
                currency=ctx.currency,
                total=total_d,
                outstanding=Decimal("0.00"),
                rate=None,
                functional_currency=ctx.currency,
                functional_total=total_d,
                functional_outstanding=Decimal("0.00"),
                status="draft",
                created_at=now(),
            )
        )
        ar = ledger.account_by_number(ctx, "1200")["id"]
        sales = ledger.account_by_number(ctx, "4100")["id"]
        ledger.post(
            ctx,
            posting_date,
            "sales_invoice",
            inv_id,
            [
                ledger.Line(ar, debit=total_d, party_id=pid),
                ledger.Line(sales, credit=total_d),
            ],
        )
        ctx.conn.execute(
            inv_table.update()
            .where(inv_table.c.id == inv_id)
            .values(status="submitted", outstanding=total_d, functional_outstanding=total_d)
        )
    return inv_id


def _post_card(engine, action, fields, owner):
    card = door.act(engine, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def test_1_worked_example(fresh):
    _direct_invoice(
        fresh,
        customer="Acme Corporation",
        posting_date=date(2026, 1, 16),
        due_date=date(2026, 2, 15),
        total="270.00",
        number="INV-1",
    )
    _direct_invoice(
        fresh,
        customer="Acme Corporation",
        posting_date=date(2026, 2, 23),
        due_date=date(2026, 3, 25),
        total="100.00",
        number="INV-2",
    )
    _direct_invoice(
        fresh,
        customer="Wayne Enterprises",
        posting_date=date(2026, 3, 11),
        due_date=date(2026, 4, 10),
        total="50.00",
        number="INV-3",
    )
    res = door.act(
        fresh,
        "get_report",
        {"report": "aged_receivables", "as_of": "2026-03-31"},
        _owner(fresh),
    )
    assert res["kind"] == "read"
    assert res["data"]["total"] == "420.00"
    assert res["data"]["buckets"] == {
        "current": "50.00",
        "1_30": "100.00",
        "31_60": "270.00",
        "61_90": "0",
        "over_90": "0",
    }
    rows = res["data"]["rows"]
    assert [(r["invoice"], r["outstanding"], r["bucket"], r["age_days"]) for r in rows] == [
        ("INV-1", "270.00", "31_60", 44),
        ("INV-2", "100.00", "1_30", 6),
        ("INV-3", "50.00", "current", -10),
    ]
    assert [(r["customer"], r["due_date"]) for r in rows] == [
        ("Acme Corporation", "2026-02-15"),
        ("Acme Corporation", "2026-03-25"),
        ("Wayne Enterprises", "2026-04-10"),
    ]
    assert [(s["customer"], s["total"]) for s in res["data"]["subtotals"]] == [
        ("Acme Corporation", "370.00"),
        ("Wayne Enterprises", "50.00"),
    ]
    assert res["data"]["total_row"]["total"] == "420.00"
    assert res["text"] == (
        "420.00 owed at 31 Mar 2026: 50.00 current, 100.00 1-30 days, 270.00 31-60 days.\n"
        "  Acme Corporation  INV-1  due 15 Feb 2026  44 days late  270.00  31-60 days\n"
        "  Acme Corporation  INV-2  due 25 Mar 2026  6 days late  100.00  1-30 days\n"
        "  Wayne Enterprises  INV-3  due 10 Apr 2026  due in 10 days  50.00  current"
    )
    assert [(a["what"], a["of"], a["value"]) for a in res["amounts"]] == [
        ("total", "owed", "420.00"),
        ("row", "current", "50.00"),
        ("row", "1-30 days", "100.00"),
        ("row", "31-60 days", "270.00"),
        ("outstanding", "INV-1", "270.00"),
        ("outstanding", "INV-2", "100.00"),
        ("outstanding", "INV-3", "50.00"),
    ]


def test_2_partly_paid_keeps_one_row_with_outstanding(fresh):
    _ensure_customer(fresh, "Acme Corporation")
    _ensure_item(fresh, "Test Service", "100.00")
    owner = _owner(fresh)
    posted = _post_card(
        fresh,
        "create_invoice",
        {"customer": "Acme Corporation", "items": [{"item": "Test Service", "quantity": "1"}]},
        owner,
    )
    number = posted["data"]["number"]
    _post_card(
        fresh,
        "record_payment",
        {"customer": "Acme Corporation", "amount": "10.00", "invoice": number},
        owner,
    )
    res = door.act(fresh, "get_report", {"report": "aged_receivables"}, owner)
    assert res["kind"] == "read"
    assert res["data"]["total"] == "90.00"
    rows = res["data"]["rows"]
    assert len(rows) == 1
    assert rows[0]["invoice"] == number
    assert rows[0]["outstanding"] == "90.00"
    assert rows[0]["bucket"] == "current"
    assert "90.00" in res["text"]


def test_3_customer_filter_limits_rows_and_total(fresh):
    _direct_invoice(
        fresh,
        customer="Acme Corporation",
        posting_date=date(2026, 1, 16),
        due_date=date(2026, 2, 15),
        total="270.00",
        number="INV-1",
    )
    _direct_invoice(
        fresh,
        customer="Wayne Enterprises",
        posting_date=date(2026, 2, 23),
        due_date=date(2026, 3, 25),
        total="100.00",
        number="INV-2",
    )
    res = door.act(
        fresh,
        "get_report",
        {"report": "aged_receivables", "as_of": "2026-03-31", "customer": "Wayne Enterprises"},
        _owner(fresh),
    )
    assert res["kind"] == "read"
    assert res["data"]["total"] == "100.00"
    assert res["data"]["customer"] == "Wayne Enterprises"
    assert [r["customer"] for r in res["data"]["rows"]] == ["Wayne Enterprises"]
    assert [r["invoice"] for r in res["data"]["rows"]] == ["INV-2"]
    assert res["data"]["buckets"]["1_30"] == "100.00"
    assert res["data"]["buckets"]["31_60"] == "0"
    assert "Wayne Enterprises" in res["text"]
    assert "Acme Corporation" not in res["text"]


def test_4_unknown_customer_refuses(fresh):
    res = door.act(
        fresh,
        "get_report",
        {"report": "aged_receivables", "customer": "Nobody Xyz"},
        _owner(fresh),
    )
    assert res["kind"] == "refusal"
    assert res["code"] == "customer_unknown"


def test_5_nothing_owed_answers_no_entries(fresh):
    res = door.act(
        fresh,
        "get_report",
        {"report": "aged_receivables", "as_of": "2026-03-31"},
        _owner(fresh),
    )
    assert res["kind"] == "read"
    assert res["data"]["rows"] == []
    assert res["data"]["total"] == "0"
    assert "No entries in that period." in res["text"]


def test_6_bucket_edges(fresh):
    as_of = date(2026, 3, 31)
    cases = [
        ("INV-D0", 0, "current"),
        ("INV-D1", 1, "1_30"),
        ("INV-D30", 30, "1_30"),
        ("INV-D31", 31, "31_60"),
        ("INV-D60", 60, "31_60"),
        ("INV-D61", 61, "61_90"),
        ("INV-D90", 90, "61_90"),
        ("INV-D91", 91, "over_90"),
    ]
    for number, age, _ in cases:
        due = as_of - timedelta(days=age)
        posting = due - timedelta(days=30) if due - timedelta(days=30) <= as_of else due
        # Posting must be on or before as_of; for old dues it is, for today it is due itself.
        if posting > as_of:
            posting = due
        _direct_invoice(
            fresh,
            customer="Acme Corporation",
            posting_date=posting,
            due_date=due,
            total="10.00",
            number=number,
        )
    # Not yet due is current too.
    _direct_invoice(
        fresh,
        customer="Acme Corporation",
        posting_date=date(2026, 3, 11),
        due_date=date(2026, 4, 10),
        total="10.00",
        number="INV-FUT",
    )
    res = door.act(
        fresh,
        "get_report",
        {"report": "aged_receivables", "as_of": "2026-03-31"},
        _owner(fresh),
    )
    assert res["kind"] == "read"
    by = {r["invoice"]: r for r in res["data"]["rows"]}
    for number, age, bucket in cases:
        assert by[number]["bucket"] == bucket, (number, age)
        assert by[number]["age_days"] == age
    assert by["INV-FUT"]["bucket"] == "current"
    assert by["INV-D0"]["bucket"] == "current"
    # Posting after as-of is excluded.
    _direct_invoice(
        fresh,
        customer="Acme Corporation",
        posting_date=date(2026, 4, 1),
        due_date=date(2026, 5, 1),
        total="999.00",
        number="INV-LATE",
    )
    res2 = door.act(
        fresh,
        "get_report",
        {"report": "aged_receivables", "as_of": "2026-03-31"},
        _owner(fresh),
    )
    assert "INV-LATE" not in [r["invoice"] for r in res2["data"]["rows"]]


def test_7_opening_receivable_counts_as_invoice(fresh):
    owner = _owner(fresh)
    card = door.act(
        fresh,
        "record_opening_position",
        {
            "bank_lines": [{"account": "Bank", "amount": "5000.00"}],
            "customer_lines": [
                {
                    "customer": "Old Customer",
                    "amount": "200.00",
                    "old_reference": "OLD-1",
                    "due_date": "2026-02-15",
                },
                {"customer": "Old Customer", "amount": "50.00", "old_reference": "OLD-2"},
            ],
        },
        owner,
    )
    assert card["kind"] == "card", card
    posted = door.approve(fresh, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    res = door.act(
        fresh,
        "get_report",
        {"report": "aged_receivables", "as_of": "2026-03-31"},
        owner,
    )
    assert res["kind"] == "read"
    by = {r["invoice"]: r for r in res["data"]["rows"]}
    assert by["OLD-1"]["outstanding"] == "200.00"
    assert by["OLD-1"]["bucket"] == "31_60"
    assert by["OLD-1"]["due_date"] == "2026-02-15"
    # No due date: aged on the posting date (the books start), so over 90 days.
    assert by["OLD-2"]["bucket"] == "over_90"
    assert res["data"]["total"] == "250.00"


def test_8_future_as_of_caps_at_today(fresh):
    _direct_invoice(
        fresh,
        customer="Acme Corporation",
        posting_date=date(2026, 3, 10),
        due_date=date(2026, 4, 9),
        total="100.00",
        number="INV-1",
    )
    today = door.books(fresh)["today"]
    res = door.act(
        fresh,
        "get_report",
        {"report": "aged_receivables", "as_of": "2027-01-01"},
        _owner(fresh),
    )
    assert res["kind"] == "read"
    assert res["data"]["as_of"] == today
    assert "today" in res["text"].lower()
    assert "2027" in res["text"] or "asked" in res["text"].lower()
