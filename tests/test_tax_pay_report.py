"""Tax payments and the tax owed report.

Fresh made-up books. OH-ST-6 at 6% is seeded through the rate actions, plain
invoices go through the sales actions, and their tax rows are seeded through
tax.store with the posted voucher ids. No test posts a taxed invoice: this
suite does not wait for the report work.
"""
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from erpclaw_core import approvals
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.core_contracts import GetMetric, get_metric
from erpclaw_core.plugins import REGISTRY
from erpclaw_core.principals import rights_to_approve
from erpclaw_sales import tables as st
from erpclaw_tax.compute import StoreIn, store_fn
from erpclaw_tax import tables_rates as rt

OCT = {"kind": "from_to", "start": "2026-10-01", "end": "2026-10-31"}


def approve_write(engine, contract, **args):
    card = approvals.propose(engine, REGISTRY.contracts[contract], args)
    return card, approvals.approve(engine, card.approval_id, card.digest)


def add_ohst6(engine):
    card, out = approve_write(engine, "add_tax_rate", name="OH-ST-6", kind="sale", rate="6")
    assert out.status == "committed", out.text
    return out


def tax_version_id(engine):
    with engine.connect() as conn:
        return conn.execute(select(rt.tax_rate.c.id).where(
            rt.tax_rate.c.name == "OH-ST-6")).scalar_one()


def post_invoice(engine, customer, lines):
    """A plain invoice through the sales action; returns (number, id, posting_date)."""
    card, out = approve_write(engine, "create_invoice", customer=customer,
                              items=[{"item": item, "quantity": qty} for item, qty in lines])
    assert out.status == "committed", out.text
    with engine.connect() as conn:
        inv = conn.execute(select(st.invoice).where(
            st.invoice.c.operation_key == out.operation_key)).mappings().one()
    return inv["number"], inv["id"], inv["posting_date"]


def invoice_lines(engine, inv_id):
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(select(st.invoice_line).where(
            st.invoice_line.c.invoice_id == inv_id).order_by(st.invoice_line.c.line_no)).mappings()]


def store_tax(engine, voucher_type, voucher_id, posting_date, rows, direction="out",
              owner="sales_invoice_line"):
    """Seed tax rows through tax.store: rows is [(line_id, line_no, base, amount)]."""
    version = tax_version_id(engine)
    with engine.begin() as conn:
        return store_fn(company_ctx(conn), StoreIn(
            voucher_type=voucher_type, voucher_id=voucher_id, posting_date=posting_date,
            direction=direction,
            lines=[{"line_no": no, "line_id": lid, "owner_type": owner,
                    "taxes": [{"tax_id": version, "base": base, "amount": amount}]}
                   for lid, no, base, amount in rows]))


def store_line_taxes(engine, inv_id, posting_date, rate=Decimal("6")):
    """Each invoice line's tax rows at `rate` percent, through tax.store."""
    rows = []
    for ln in invoice_lines(engine, inv_id):
        base = ln["amount"]
        amount = (base * rate / 100).quantize(Decimal("0.01"))
        rows.append((ln["id"], ln["line_no"], format(base, "f"), format(amount, "f")))
    return store_tax(engine, "sales_invoice", inv_id, posting_date, rows)


def seed_20500(engine):
    """Invoices base 20,500.00 with 6% tax rows: 1,230.00 collected."""
    add_ohst6(engine)
    _, inv1, d1 = post_invoice(engine, "Hooli", [("Copper Wire", 125), ("Circuit Board", 200)])
    _, inv2, d2 = post_invoice(engine, "Initech", [("Copper Wire", 200), ("Motor Housing Unit", 20)])
    store_line_taxes(engine, inv1, d1)
    store_line_taxes(engine, inv2, d2)


def owed(engine, period=OCT):
    with engine.connect() as conn:
        return get_metric(company_ctx(conn), GetMetric(metric="tax_owed", period=dict(period)))


def tax_posting(engine, number, voucher_type="tax_payment"):
    """A tax posting with its lines as (account number, debit, credit)."""
    with engine.connect() as conn:
        posting = conn.execute(select(m.posting).where(
            m.posting.c.voucher_type == voucher_type,
            m.posting.c.voucher_id == number)).mappings().one()
        lines = conn.execute(select(m.ledger_entry, m.account.c.number).join(
            m.account, m.account.c.id == m.ledger_entry.c.account_id).where(
            m.ledger_entry.c.posting_id == posting["id"]
        ).order_by(m.ledger_entry.c.line_no)).mappings().all()
    return dict(posting), [(ln["number"], ln["debit"], ln["credit"]) for ln in lines]


def test_report_with_invoices_and_no_payments(engine):
    seed_20500(engine)
    r = owed(engine)
    assert r.data["value"] == "1230.00"
    assert r.data["rows"] == [{"name": "OH-ST-6", "value": "1230.00"}]
    assert "OH-ST-6" in r.text
    assert "collected 1,230.00 on base 20,500.00" in r.text
    assert "paid 0.00 to the office" in r.text


def test_pay_twice_then_nothing_owed(engine):
    seed_20500(engine)
    _, first = approve_write(engine, "record_tax_payment", tax="OH-ST-6", amount="1000.00")
    assert first.status == "committed", first.text
    assert first.data["number"] == "TPAY-2026-00001"
    posting, lines = tax_posting(engine, "TPAY-2026-00001")
    assert posting["memo"] == "Tax payment OH-ST-6"
    assert lines == [("2210", Decimal("1000.00"), Decimal("0.00")),
                     ("1100", Decimal("0.00"), Decimal("1000.00"))]
    assert "Owed after: 230.00 USD." in first.text
    assert {"what": "outstanding", "of": "OH-ST-6", "value": "230.00",
            "currency": "USD"} in first.amounts
    assert owed(engine).data["value"] == "230.00"

    _, second = approve_write(engine, "record_tax_payment", tax="OH-ST-6", amount="230.00")
    assert second.status == "committed", second.text
    assert second.data["number"] == "TPAY-2026-00002"
    _, lines = tax_posting(engine, "TPAY-2026-00002")
    assert lines == [("2210", Decimal("230.00"), Decimal("0.00")),
                     ("1100", Decimal("0.00"), Decimal("230.00"))]
    assert "Owed after: 0.00 USD." in second.text
    assert owed(engine).data["value"] == "0.00"


def test_overpay_warns_and_leaves_a_credit(engine):
    add_ohst6(engine)
    card = approvals.propose(engine, REGISTRY.contracts["record_tax_payment"],
                             {"tax": "OH-ST-6", "amount": "50.00"})
    assert card.status == "card", card.text
    assert card.card["title"] == "Record a tax payment"
    assert card.card["books"] == ["Tax payable \u2014 OH-ST-6 \u221250.00", "Bank \u221250.00"]
    assert "This leaves a credit of 50.00 with the office." in card.card["warnings"]
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out.text
    assert owed(engine).data["value"] == "-50.00"


def test_refund_mirrors_and_raises_owed(engine):
    seed_20500(engine)
    _, out = approve_write(engine, "record_tax_refund", tax="OH-ST-6", amount="50.00")
    assert out.status == "committed", out.text
    assert out.data["number"] == "TREF-2026-00001"
    _, lines = tax_posting(engine, "TREF-2026-00001")
    assert lines == [("1100", Decimal("50.00"), Decimal("0.00")),
                     ("2210", Decimal("0.00"), Decimal("50.00"))]
    assert owed(engine).data["value"] == "1280.00"


def test_reverse_payment_mirrors(engine):
    add_ohst6(engine)
    _, pay = approve_write(engine, "record_tax_payment", tax="OH-ST-6", amount="1000.00")
    number = pay.data["number"]
    assert number == "TPAY-2026-00001"
    _, rev = approve_write(engine, "reverse_tax_payment", payment=number, reason="recorded twice")
    assert rev.status == "committed", rev.text
    original, _ = tax_posting(engine, number)
    reversal, lines = tax_posting(engine, number, "tax_payment:reversal")
    assert reversal["reverses_posting_id"] == original["id"]
    assert lines == [("2210", Decimal("0.00"), Decimal("1000.00")),
                     ("1100", Decimal("1000.00"), Decimal("0.00"))]
    assert rights_to_approve("reverse_tax_payment") == ("approve", "post", "reverse")
    with pytest.raises(Refusal) as e:
        approvals.propose(engine, REGISTRY.contracts["reverse_tax_payment"],
                          {"payment": number, "reason": "again"})
    assert e.value.code == "already_reversed"
    assert e.value.message == f"{number} is already reversed."
    with pytest.raises(Refusal) as e:
        approvals.propose(engine, REGISTRY.contracts["reverse_tax_payment"],
                          {"payment": "TPAY-2026-99999", "reason": "missing"})
    assert e.value.code == "payment_unknown"
    assert e.value.message == "I can't find tax payment 'TPAY-2026-99999'."


def test_refusals_write_nothing(engine):
    add_ohst6(engine)

    def counts():
        with engine.connect() as conn:
            return (conn.execute(select(func.count()).select_from(m.posting)).scalar_one(),
                    conn.execute(select(func.count()).select_from(m.ledger_entry)).scalar_one())

    before = counts()

    def refused(args, code):
        with pytest.raises(Refusal) as e:
            approvals.propose(engine, REGISTRY.contracts["record_tax_payment"], args)
        assert e.value.code == code
        assert counts() == before

    refused({"tax": "OH-ST-6", "amount": "10.00", "date": "2026-10-27"}, "future_date")
    refused({"tax": "OH-ST-6", "amount": "0"}, "tax_payment_bad_amount")
    refused({"tax": "OH-ST-6", "amount": "-5.00"}, "tax_payment_bad_amount")
    refused({"tax": "OH-ST-6", "amount": "10.001"}, "tax_payment_bad_amount")
    refused({"tax": "NOPE", "amount": "10.00"}, "tax_unknown")
    refused({"tax": "OH-ST-6", "amount": "10.00", "account": "NOPE"}, "tax_account_unknown")


def test_empty_period_answers_zeros(engine):
    add_ohst6(engine)
    r = owed(engine, {"kind": "from_to", "start": "2026-01-01", "end": "2026-01-31"})
    assert r.data["value"] == "0.00"
    assert "no data" not in r.text
    assert "01 Jan 2026 to 31 Jan 2026" in r.text
    assert (r.data["from"], r.data["to"]) == ("2026-01-01", "2026-01-31")


def test_credit_note_lowers_collected(engine):
    add_ohst6(engine)
    number, inv_id, day = post_invoice(engine, "Hooli", [("Copper Wire", 10)])
    store_line_taxes(engine, inv_id, day)
    assert owed(engine).data["value"] == "16.80"
    _, cn = approve_write(engine, "create_credit_note", invoice=number, everything=True)
    assert cn.status == "committed", cn.text
    with engine.connect() as conn:
        note = conn.execute(select(st.credit_note).where(
            st.credit_note.c.operation_key == cn.operation_key)).mappings().one()
        line = conn.execute(select(st.credit_note_line).where(
            st.credit_note_line.c.credit_note_id == note["id"])).mappings().one()
    store_tax(engine, "sales_credit_note", note["id"], note["posting_date"],
              [(line["id"], line["line_no"], "-280.00", "-16.80")],
              owner="sales_credit_note_line")
    r = owed(engine)
    assert r.data["value"] == "0.00"
    assert "collected 0.00 on base 0.00" in r.text
