"""A credit note credits the tax that its invoice charged, no more.

A whole-invoice credit of an invoice that charged no tax credits no tax, even
when `tax_line` report rows were seeded for that invoice afterwards (the
tax-owed report reads those rows; the invoice's two-line posting proves it
charged no tax). A whole-invoice credit of an invoice that charged tax credits
that tax.
"""
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import approvals
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import REGISTRY
from erpclaw_sales import tables as st
from erpclaw_tax import tables_rates as rt
from erpclaw_tax.compute import StoreIn, store_fn


def approve_write(engine, contract, **args):
    card = approvals.propose(engine, REGISTRY.contracts[contract], args)
    return card, approvals.approve(engine, card.approval_id, card.digest)


def add_ohst6(engine):
    card, out = approve_write(engine, "add_tax_rate", name="OH-ST-6", kind="sale", rate="6")
    assert out.status == "committed", out.text
    return out


def post_invoice(engine, customer, lines, taxes=None):
    """A submitted invoice; `taxes` names each line's taxes when given."""
    items = []
    for item, qty in lines:
        row = {"item": item, "quantity": qty}
        if taxes:
            row["taxes"] = list(taxes)
        items.append(row)
    card, out = approve_write(engine, "create_invoice", customer=customer, items=items)
    assert out.status == "committed", out.text
    with engine.connect() as conn:
        inv = conn.execute(select(st.invoice).where(
            st.invoice.c.operation_key == out.operation_key)).mappings().one()
    return dict(inv)


def seed_invoice_tax_rows(engine, inv):
    """Report rows for each invoice line at 6%, as the tax-owed tests seed them."""
    version = None
    with engine.connect() as conn:
        version = conn.execute(select(rt.tax_rate.c.id).where(
            rt.tax_rate.c.name == "OH-ST-6")).scalar_one()
        lines = [dict(r) for r in conn.execute(select(st.invoice_line).where(
            st.invoice_line.c.invoice_id == inv["id"]).order_by(st.invoice_line.c.line_no)).mappings()]
    rows = []
    for ln in lines:
        base = ln["amount"]
        amount = (base * Decimal("6") / 100).quantize(Decimal("0.01"))
        rows.append((ln["id"], ln["line_no"], format(base, "f"), format(amount, "f")))
    with engine.begin() as conn:
        store_fn(company_ctx(conn), StoreIn(
            voucher_type="sales_invoice", voucher_id=inv["id"], posting_date=inv["posting_date"],
            direction="out",
            lines=[{"line_no": no, "line_id": lid, "owner_type": "sales_invoice_line",
                    "taxes": [{"tax_id": version, "base": base, "amount": amount}]}
                   for lid, no, base, amount in rows]))


def card_lines(card):
    return [(label, value) for label, value in card.card["lines"]]


def credit_posting_lines(engine, credit_id):
    with engine.connect() as conn:
        posting = conn.execute(select(m.posting).where(
            m.posting.c.voucher_type == "sales_credit_note",
            m.posting.c.voucher_id == credit_id)).mappings().one()
        lines = conn.execute(select(m.ledger_entry, m.account.c.number).join(
            m.account, m.account.c.id == m.ledger_entry.c.account_id).where(
            m.ledger_entry.c.posting_id == posting["id"]
        ).order_by(m.ledger_entry.c.line_no)).mappings().all()
    return [(ln["number"], ln["debit"], ln["credit"]) for ln in lines]


def test_whole_credit_of_untaxed_invoice_credits_no_tax(engine):
    add_ohst6(engine)
    inv = post_invoice(engine, "Hooli", [("Copper Wire", 10)])
    assert inv["total"] == Decimal("280.00")
    assert inv["outstanding"] == Decimal("280.00")
    seed_invoice_tax_rows(engine, inv)
    card = approvals.propose(engine, REGISTRY.contracts["create_credit_note"],
                             {"invoice": inv["number"], "everything": True})
    assert card.status == "card", card.text
    lines = card_lines(card)
    assert ("Tax", "No tax on any line.") in lines
    assert ("Total credit", "280.00 USD") in lines
    assert ("Outstanding after", "0.00 USD") in lines
    assert ("Untaxed", "280.00 USD") not in lines
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out.text
    assert out.data["total"] == "280.00"
    with engine.connect() as conn:
        note = conn.execute(select(st.credit_note).where(
            st.credit_note.c.operation_key == out.operation_key)).mappings().one()
        after = conn.execute(select(st.invoice).where(
            st.invoice.c.id == inv["id"])).mappings().one()
    assert note["total"] == Decimal("280.00")
    assert after["outstanding"] == Decimal("0.00")
    assert after["status"] == "credited"
    assert credit_posting_lines(engine, note["id"]) == [
        ("4130", Decimal("280.00"), Decimal("0.00")),
        ("1200", Decimal("0.00"), Decimal("280.00")),
    ]


def test_whole_credit_of_taxed_invoice_credits_that_tax(engine):
    add_ohst6(engine)
    inv = post_invoice(engine, "Hooli", [("Copper Wire", 10)], taxes=["OH-ST-6"])
    assert inv["total"] == Decimal("296.80")
    assert inv["outstanding"] == Decimal("296.80")
    card = approvals.propose(engine, REGISTRY.contracts["create_credit_note"],
                             {"invoice": inv["number"], "everything": True})
    assert card.status == "card", card.text
    lines = card_lines(card)
    assert ("Tax", "OH-ST-6 on 280.00 = 16.80") in lines
    assert ("Untaxed", "280.00 USD") in lines
    assert ("Total credit", "296.80 USD") in lines
    assert ("Outstanding after", "0.00 USD") in lines
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out.text
    assert out.data["total"] == "296.80"
    with engine.connect() as conn:
        note = conn.execute(select(st.credit_note).where(
            st.credit_note.c.operation_key == out.operation_key)).mappings().one()
        after = conn.execute(select(st.invoice).where(
            st.invoice.c.id == inv["id"])).mappings().one()
    assert note["total"] == Decimal("296.80")
    assert after["outstanding"] == Decimal("0.00")
    assert after["status"] == "credited"
    assert credit_posting_lines(engine, note["id"]) == [
        ("4100", Decimal("280.00"), Decimal("0.00")),
        ("2210", Decimal("16.80"), Decimal("0.00")),
        ("1200", Decimal("0.00"), Decimal("296.80")),
    ]
