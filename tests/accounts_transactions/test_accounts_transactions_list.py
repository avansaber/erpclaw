"""list_transactions through the door, on fresh made-up books with the test mark.

Fixtures post journals (and sales invoices for party lines) directly through
ledger.post. Today is pinned to 2026-10-26 by the suite.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import accounts, db, door, ledger, masters
from erpclaw_core import models as m
from erpclaw_core import setup
from erpclaw_core.common import company_ctx

JAN = {"kind": "from_to", "start": "2026-01-01", "end": "2026-01-31"}


@pytest.fixture
def books():
    eng = empty_books()
    try:
        setup.create_company(eng, "Acme Test Co")
        db.mark_demo(eng, db.EVAL_MARK)
        with eng.begin() as conn:
            ctx = company_ctx(conn)
            accounts.create_account(ctx, number="6020", name="Travel", root="expense",
                                    parent="6000", account_type=None)
            accounts.create_account(ctx, number="6030", name="Office Supplies", root="expense",
                                    parent="6000", account_type=None)
            accounts.create_account(ctx, number="1500", name="Equipment", root="asset",
                                    parent="1000", account_type=None)
            masters.create_party(ctx, "customer", "Hooli")
            masters.create_party(ctx, "customer", "Acme Corporation")
            masters.create_party(ctx, "supplier", "Copperline Metals")
        assert door.books_marked(eng) is True
        yield eng
    finally:
        drop_everything(eng)
        eng.dispose()


def post(eng, day, voucher_type, voucher_id, spec, memo=None):
    """Post directly: spec is [(number, debit, credit, party name or None)]. Returns the seq."""
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        lines = []
        for number, debit, credit, who in spec:
            acc = ledger.account_by_number(ctx, number)
            party_id = None
            if who is not None:
                kind = "customer" if acc["account_type"] == "receivable" else "supplier"
                party_id = ctx.conn.execute(select(m.party.c.id).where(
                    m.party.c.company_id == ctx.company_id, m.party.c.kind == kind,
                    m.party.c.name == who)).scalar_one()
            lines.append(ledger.Line(acc["id"], debit=Decimal(debit), credit=Decimal(credit),
                                     party_id=party_id))
        return ledger.post(ctx, date.fromisoformat(day), voucher_type, voucher_id,
                           lines, memo=memo).seq


def test_bank_january_lists_opening_rows_and_closing(books):
    post(books, "2025-12-15", "journal", "JE-2025-00001",
         [("1100", "5000.00", "0.00", None), ("3100", "0.00", "5000.00", None)])
    spay = post(books, "2026-01-05", "journal", "SPAY-2026-00001",
                [("6100", "250.00", "0.00", None), ("1100", "0.00", "250.00", None)])
    pay = post(books, "2026-01-09", "journal", "PAY-2026-00003",
               [("1100", "270.00", "0.00", None), ("4100", "0.00", "270.00", None)])
    out = door.act(books, "list_transactions", {"account": "1100", "period": JAN}, door.person(books))
    assert out["kind"] == "read", out
    assert "1100 Bank, 01 Jan 2026 to 31 Jan 2026." in out["text"]
    assert "Opening 5,000.00." in out["text"]
    assert "5 Jan SPAY-2026-00001 out 250.00, balance 4,750.00." in out["text"]
    assert "9 Jan PAY-2026-00003 in 270.00, balance 5,020.00." in out["text"]
    assert "Closing 5,020.00." in out["text"]
    assert out["data"] == {
        "rows": [
            {"date": "2026-01-05", "seq": spay, "voucher": "SPAY-2026-00001", "memo": None,
             "debit": "0.00", "credit": "250.00", "party": None, "balance": "4750.00"},
            {"date": "2026-01-09", "seq": pay, "voucher": "PAY-2026-00003", "memo": None,
             "debit": "270.00", "credit": "0.00", "party": None, "balance": "5020.00"},
        ],
        "opening": "5000.00", "closing": "5020.00", "count": 2, "page": 1}
    assert out["amounts"] == [
        {"what": "value", "of": "opening", "value": "5000.00", "currency": "USD"},
        {"what": "value", "of": "closing", "value": "5020.00", "currency": "USD"}]


def test_party_filter_returns_only_that_party(books):
    post(books, "2026-01-10", "sales_invoice", "INV-2026-00001",
         [("1200", "100.00", "0.00", "Hooli"), ("4100", "0.00", "100.00", None)])
    post(books, "2026-01-11", "sales_invoice", "INV-2026-00002",
         [("1200", "200.00", "0.00", "Acme Corporation"), ("4100", "0.00", "200.00", None)])
    owner = door.person(books)
    out = door.act(books, "list_transactions",
                   {"account": "1200", "party": "Hooli", "period": JAN}, owner)
    assert out["kind"] == "read", out
    assert {r["party"] for r in out["data"]["rows"]} == {"Hooli"}
    assert out["data"]["count"] == 1
    assert out["data"]["rows"][0]["voucher"] == "INV-2026-00001"
    assert "for Hooli" in out["text"]
    out = door.act(books, "list_transactions", {"party": "Hooli", "period": JAN}, owner)
    assert out["kind"] == "read", out
    assert {r.get("party") for r in out["data"]["rows"]} == {"Hooli"}
    assert out["data"]["opening"] == "0.00"


def test_unknown_account_refuses(books):
    out = door.act(books, "list_transactions", {"account": "No Such Account", "period": JAN},
                   door.person(books))
    assert out["kind"] == "refusal", out
    assert out["code"] == "account_unknown"


def test_end_before_start_refuses_bad_period(books):
    out = door.act(books, "list_transactions",
                   {"period": {"kind": "from_to", "start": "2026-01-31", "end": "2026-01-01"}},
                   door.person(books))
    assert out["kind"] == "refusal", out
    assert out["code"] == "bad_period"
    assert out["text"] == "The end date is before the start date."


def test_unknown_party_refuses_with_customer_and_supplier_choices(books):
    out = door.act(books, "list_transactions", {"party": "Zzz", "period": JAN}, door.person(books))
    assert out["kind"] == "refusal", out
    assert out["code"] == "party_unknown"
    assert out["text"] == "I can't find a customer or supplier called 'Zzz'."
    labels = [c["label"] for c in out["choices"]]
    assert {"Hooli", "Acme Corporation", "Copperline Metals"} <= set(labels)
    assert all(c["fields"] == {"party": c["label"]} for c in out["choices"])


def test_party_matching_two_kinds_refuses_with_the_fits(books):
    with books.begin() as conn:
        masters.create_party(company_ctx(conn), "supplier", "Hooli Supplies")
    out = door.act(books, "list_transactions", {"party": "hooli", "period": JAN}, door.person(books))
    assert out["kind"] == "refusal", out
    assert out["code"] == "party_ambiguous"
    assert [c["label"] for c in out["choices"]] == ["Hooli", "Hooli Supplies"]


def test_default_period_is_the_current_month_to_today(books):
    post(books, "2026-09-15", "journal", "JE-2026-00001",
         [("6100", "10.00", "0.00", None), ("1100", "0.00", "10.00", None)])
    post(books, "2026-10-10", "journal", "JE-2026-00002",
         [("6100", "20.00", "0.00", None), ("1100", "0.00", "20.00", None)])
    out = door.act(books, "list_transactions", {"account": "6100"}, door.person(books))
    assert out["kind"] == "read", out
    assert "01 Oct 2026 to 26 Oct 2026" in out["text"]
    assert [r["voucher"] for r in out["data"]["rows"]] == ["JE-2026-00002"]
    assert out["data"]["count"] == 1


def test_empty_page_still_computes_opening_and_closing(books):
    post(books, "2026-01-09", "journal", "JE-2026-00004",
         [("6020", "45.00", "0.00", None), ("1100", "0.00", "45.00", None)])
    out = door.act(books, "list_transactions", {"account": "6020", "period": JAN, "page": 2},
                   door.person(books))
    assert out["kind"] == "read", out
    assert out["data"]["rows"] == []
    assert out["data"]["count"] == 1 and out["data"]["page"] == 2
    assert out["data"]["opening"] == "0.00" and out["data"]["closing"] == "45.00"
    assert "No lines on page 2." in out["text"]
    assert "Opening 0.00." in out["text"] and "Closing 45.00." in out["text"]


def test_all_accounts_lists_every_line_with_zero_opening(books):
    post(books, "2026-01-09", "journal", "JE-2026-00004", memo="taxi",
         spec=[("6020", "45.00", "0.00", None), ("1100", "0.00", "45.00", None)])
    out = door.act(books, "list_transactions", {"period": JAN}, door.person(books))
    assert out["kind"] == "read", out
    assert out["data"]["opening"] == "0.00"
    assert out["data"]["count"] == 2
    assert [(r["voucher"], r["debit"], r["credit"], r["balance"]) for r in out["data"]["rows"]] == [
        ("JE-2026-00004", "45.00", "0.00", "45.00"),
        ("JE-2026-00004", "0.00", "45.00", "0.00")]
    assert out["data"]["rows"][0]["memo"] == "taxi"
    assert out["data"]["closing"] == "0.00"
    assert "All accounts, 01 Jan 2026 to 31 Jan 2026." in out["text"]
    assert "6020 Travel in 45.00" in out["text"]
