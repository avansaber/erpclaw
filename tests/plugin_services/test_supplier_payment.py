"""The core's supplier payment through a planted caller: the preview's lines, a card that pays a debt in full,
the refusal above what is owed, two payments on one card, and the pay_supplier card unchanged."""
from __future__ import annotations

import json
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import approvals, ledger
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.payable_tables import supplier_payable, supplier_payment
from erpclaw_core.plugins import REGISTRY, call_service

import services_caller as caller
from service_plugins import install
from conftest import empty_books


BILL_DATE = "2026-10-20"
PAY_DATE = "2026-10-26"


def run(engine, contract, args):
    card = approvals.propose(engine, REGISTRY.contracts[contract], args)
    return approvals.approve(engine, card.approval_id, card.digest)


def owing(engine, supplier, amount):
    out = run(engine, "add_supplier", {"name": supplier})
    assert out.status == "committed", out.text
    out = run(engine, "record_bill", {"supplier": supplier, "date": BILL_DATE,
                                     "lines": [{"account": "6300", "amount": amount}]})
    assert out.status == "committed", out.text


def ids(engine, supplier):
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        supplier_id = conn.execute(select(m.party.c.id).where(
            m.party.c.company_id == ctx.company_id, m.party.c.name == supplier)).scalar_one()
        bank_id = ledger.account_by_number(ctx, "1100")["id"]
    return supplier_id, bank_id


def payment_input(supplier_id, bank_id, amount, reference=None):
    return {"supplier_id": supplier_id, "account_id": bank_id,
            "amount": {"value": amount, "currency": "USD"}, "date": PAY_DATE, "reference": reference}


@pytest.fixture
def books(engine, monkeypatch):
    install(monkeypatch, engine, caller.plugin())
    return engine


def test_the_preview_shows_the_posting_lines_and_binds_its_rows(books, monkeypatch):
    owing(books, "Harbor Paper Supply", "300.00")
    supplier_id, bank_id = ids(books, "Harbor Paper Supply")
    with books.connect() as conn:
        ctx = company_ctx(conn)
        payments = conn.execute(select(supplier_payment.c.id)).all()
        series = conn.execute(select(m.number_series.c.next_value).where(
            m.number_series.c.company_id == ctx.company_id,
            m.number_series.c.series == "SPAY")).all()
        out = call_service(ctx, "caller", "core.preview_supplier_payment",
                           payment_input(supplier_id, bank_id, "300.00"))
        assert out["lines"] == [
            {"account_number": "2100", "account_name": "Accounts Payable", "debit": "300.00", "credit": "0",
             "party": "Harbor Paper Supply"},
            {"account_number": "1100", "account_name": "Bank", "debit": "0", "credit": "300.00", "party": ""}]
        assert (out["supplier"], out["amount"], out["currency"], out["owed_after"]) == (
            "Harbor Paper Supply", "300.00", "USD", "0.00")
        assert out["allocations"] == [{"bill": out["allocations"][0]["bill"], "applied": "300.00",
                                       "remains": "0.00"}]
        assert ["company", ctx.company_id] in out["read_set"]
        assert any(table == "supplier_payable" for table, _ in out["read_set"])
        rows = {row["label"]: row["value"] for row in out["card_rows"]}
        assert rows["Supplier"] == "Harbor Paper Supply"
        assert "300.00" in rows["Amount"]
        assert conn.execute(select(supplier_payment.c.id)).all() == payments  # nothing written
        assert conn.execute(select(m.number_series.c.next_value).where(  # no number taken
            m.number_series.c.company_id == ctx.company_id,
            m.number_series.c.series == "SPAY")).all() == series


def test_a_card_pays_a_debt_in_full(books):
    owing(books, "Harbor Paper Supply", "300.00")
    supplier_id, bank_id = ids(books, "Harbor Paper Supply")
    out = run(books, "caller_pay_supplier", {"supplier_id": supplier_id, "account_id": bank_id,
                                             "amount": "300.00", "currency": "USD", "date": PAY_DATE,
                                             "reference": "line-9"})
    assert out.status == "committed", out.text
    assert out.data["number"].startswith("SPAY-")
    with books.connect() as conn:
        ctx = company_ctx(conn)
        pay = dict(conn.execute(select(supplier_payment).where(
            supplier_payment.c.company_id == ctx.company_id,
            supplier_payment.c.number == out.data["number"])).mappings().one())
        assert pay["id"] == out.data["id"] and pay["operation_key"] is None
        assert (pay["amount"], pay["unallocated"]) == (Decimal("300.00"), Decimal("0.00"))
        item = dict(conn.execute(select(supplier_payable).where(
            supplier_payable.c.company_id == ctx.company_id,
            supplier_payable.c.supplier_id == supplier_id)).mappings().one())
        assert (item["status"], item["outstanding"]) == ("paid", Decimal("0.00"))
        post = dict(conn.execute(select(m.posting).where(
            m.posting.c.company_id == ctx.company_id, m.posting.c.voucher_type == "supplier_payment",
            m.posting.c.voucher_id == pay["id"])).mappings().one())
        assert (post["memo"], post["operation_key"]) == ("line-9", None)
        entries = [dict(r) for r in conn.execute(select(m.ledger_entry).where(
            m.ledger_entry.c.posting_id == post["id"]).order_by(m.ledger_entry.c.line_no)).mappings()]
        assert [(e["account_id"], e["debit"], e["credit"], e["party_id"]) for e in entries] == [
            (ledger.account_by_number(ctx, "2100")["id"], Decimal("300.00"), Decimal("0"), supplier_id),
            (bank_id, Decimal("0"), Decimal("300.00"), None)]
        audit = dict(conn.execute(select(m.audit_log).where(
            m.audit_log.c.company_id == ctx.company_id, m.audit_log.c.action == "make_supplier_payment",
            m.audit_log.c.document_id == pay["id"])).mappings().one())
        assert json.loads(audit["detail"])["caller"] == "caller"


def test_a_payment_above_what_is_owed_is_refused(books):
    owing(books, "Harbor Paper Supply", "300.00")
    supplier_id, bank_id = ids(books, "Harbor Paper Supply")
    with pytest.raises(Refusal) as caught:
        approvals.propose(books, REGISTRY.contracts["caller_pay_supplier"],
                          {"supplier_id": supplier_id, "account_id": bank_id, "amount": "300.01",
                           "currency": "USD", "date": PAY_DATE, "reference": None})
    assert caught.value.code == "payment_above_owed"


def test_the_write_outside_a_commit_is_refused(books):
    owing(books, "Harbor Paper Supply", "300.00")
    supplier_id, bank_id = ids(books, "Harbor Paper Supply")
    with books.connect() as conn:
        with pytest.raises(Refusal) as caught:
            call_service(company_ctx(conn), "caller", "core.make_supplier_payment",
                         payment_input(supplier_id, bank_id, "300.00"))
    assert caught.value.code == "service_outside_commit"


def test_two_payments_on_one_card(books):
    owing(books, "Harbor Paper Supply", "100.00")
    owing(books, "Northwind Timber", "200.00")
    first, _ = ids(books, "Harbor Paper Supply")
    second, bank_id = ids(books, "Northwind Timber")
    out = run(books, "caller_pay_two", {"account_id": bank_id, "date": PAY_DATE, "legs": [
        {"supplier_id": first, "amount": "100.00", "currency": "USD"},
        {"supplier_id": second, "amount": "200.00", "currency": "USD"}]})
    assert out.status == "committed", out.text
    assert len(set(out.data["numbers"])) == 2 and all(n.startswith("SPAY-") for n in out.data["numbers"])
    with books.connect() as conn:
        ctx = company_ctx(conn)
        rows = conn.execute(select(supplier_payment).where(
            supplier_payment.c.company_id == ctx.company_id,
            supplier_payment.c.number.in_(out.data["numbers"])).order_by(
            supplier_payment.c.number)).mappings().all()
        assert [r["operation_key"] for r in rows] == [None, None]
        assert sorted(r["amount"] for r in rows) == [Decimal("100.00"), Decimal("200.00")]
        outstanding = conn.execute(select(supplier_payable.c.outstanding).where(
            supplier_payable.c.company_id == ctx.company_id)).scalars().all()
        assert outstanding == [Decimal("0.00"), Decimal("0.00")]


def test_the_pay_supplier_card_is_unchanged(books):
    owing(books, "Harbor Paper Supply", "150.00")
    out = run(books, "pay_supplier", {"supplier": "Harbor Paper Supply", "amount": "150.00",
                                      "date": PAY_DATE, "pay_from": "1100"})
    assert out.status == "committed", out.text
    number = out.data["number"]
    assert out.text == (f"Paid Harbor Paper Supply 150.00 USD, payment {number}. Still owed: 0.00 USD.")
    assert set(out.data) == {"id", "number", "posting_id", "supplier_id"}
    with books.connect() as conn:
        ctx = company_ctx(conn)
        pay = dict(conn.execute(select(supplier_payment).where(
            supplier_payment.c.company_id == ctx.company_id,
            supplier_payment.c.number == number)).mappings().one())
        assert pay["operation_key"]  # the card still keys its payment
        post = dict(conn.execute(select(m.posting).where(
            m.posting.c.company_id == ctx.company_id, m.posting.c.voucher_type == "supplier_payment",
            m.posting.c.voucher_id == pay["id"])).mappings().one())
        assert post["memo"] is None
