"""An undone credit note, discount or move stops counting: the next credit note, the statement and the next undo
read only what still stands.

On the demo books (Stark Manufacturing, USD), through the door, for Hooli, whose demo history is all settled (an
invoice of 1,800.00 paid, one of 140.00 cancelled), so Hooli owes 0.00 before each test. Every expected figure is
worked by hand:

- an invoice of 1 x Motor Housing Unit at 100.00 with a sales tax of 10% is 100.00 + 10.00 = 110.00; a credit
  note of that 1 takes back 100.00 + 10.00 = 110.00; once that note is undone, a new note of the same 1 takes back
  110.00 again, and the invoice owes 0.00. The tax collected in November: 10.00 - 10.00 + 10.00 - 10.00 = 0.00.
- an invoice of 5 x Motor Housing Unit at 100.00 is 500.00; a discount of 50.00 leaves 450.00; the discount undone
  leaves 500.00, on the statement as in the ledger.
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import door, ledger
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_sales import tables as t

CUSTOMER = "Hooli"


def _play(eng, owner, action, fields, monkeypatch, day):
    """One approved card on the given business day; the test fails otherwise."""
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _refuse(eng, owner, action, fields, monkeypatch, day):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    refused = door.act(eng, action, dict(fields), owner)
    assert refused["kind"] == "refusal", refused
    return refused


def _invoice(eng, owner, monkeypatch, quantity, day, taxes=()):
    item = {"item": "Motor Housing Unit", "quantity": quantity, "rate": "100.00"}
    if taxes:
        item["taxes"] = list(taxes)
    return _play(eng, owner, "create_invoice", {"customer": CUSTOMER, "items": [item]}, monkeypatch,
                 day)["data"]["number"]


def _state(eng, number):
    with eng.connect() as conn:
        row = conn.execute(select(t.invoice.c.outstanding, t.invoice.c.status).where(
            t.invoice.c.number == number)).one()
    return row.outstanding, row.status


def _note_total(eng, number):
    with eng.connect() as conn:
        return conn.execute(select(t.credit_note.c.total).where(t.credit_note.c.number == number)).scalar_one()


def _collected(eng, owner, start, end):
    out = door.act(eng, "get_report", {"report": "sales_tax",
                                       "period": {"kind": "from_to", "start": start, "end": end}}, owner)
    assert out["kind"] == "read", out
    return next(r for r in out["data"]["rows"] if r["tax"] == "VAT10")["collected"]


def _statement(eng, owner, monkeypatch, day):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    out = door.act(eng, "get_customer_statement", {"customer": CUSTOMER}, owner)
    assert out["kind"] == "read", out
    return out["data"]


def _ledger_owes(eng):
    """What the ledger says the customer owes: its lines on the receivable account 1200."""
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        receivable = ledger.account_by_number(ctx, "1200")["id"]
        party = conn.execute(select(m.party.c.id).where(m.party.c.company_id == ctx.company_id,
                                                        m.party.c.name == CUSTOMER)).scalar_one()
        lines = conn.execute(select(m.ledger_entry.c.functional_debit, m.ledger_entry.c.functional_credit).where(
            m.ledger_entry.c.company_id == ctx.company_id, m.ledger_entry.c.account_id == receivable,
            m.ledger_entry.c.party_id == party)).all()
    return sum((Decimal(d) - Decimal(c) for d, c in lines), Decimal("0.00"))


def _income_line(eng, note):
    """The credit note's line on an income account, and another income account to move it to."""
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        note_id = conn.execute(select(t.credit_note.c.id).where(t.credit_note.c.number == note)).scalar_one()
        posting = ledger.posting_for_voucher(ctx, "sales_credit_note", note_id)
        line = conn.execute(select(m.ledger_entry.c.line_no, m.account.c.number).join(
            m.account, m.account.c.id == m.ledger_entry.c.account_id).where(
            m.ledger_entry.c.posting_id == posting["id"], m.account.c.root_type == "income").order_by(
            m.ledger_entry.c.line_no)).first()
        other = conn.execute(select(m.account.c.number).where(
            m.account.c.company_id == ctx.company_id, m.account.c.root_type == "income",
            m.account.c.is_group.is_(False), m.account.c.number != line.number).order_by(m.account.c.number)
        ).scalar()
    return line.line_no, other


def test_a_taxed_credit_note_undone_after_its_move_is_undone_and_a_new_note_takes_the_tax_back(engine, monkeypatch):
    """A taxed credit note whose line a journal moved: the undo is refused naming the journal; once the journal is
    undone, the note is undone; then a new note of the same quantity takes back the full 110.00, tax included,
    not 100.00: the undone note's tax no longer counts as taken back."""
    eng, owner = engine, door.person(engine)
    _play(eng, owner, "add_tax_rate", {"name": "VAT10", "kind": "sale", "rate": "10"}, monkeypatch, "2026-11-01")
    number = _invoice(eng, owner, monkeypatch, "1", "2026-11-02", taxes=["VAT10"])
    assert _state(eng, number) == (Decimal("110.00"), "submitted")
    first = _play(eng, owner, "create_credit_note", {"invoice": number,
                                                     "items": [{"item": "Motor Housing Unit", "quantity": "1"}]},
                  monkeypatch, "2026-11-05")["data"]["number"]
    assert _note_total(eng, first) == Decimal("110.00")
    assert _state(eng, number) == (Decimal("0.00"), "credited")

    # a journal moves the note's sales line to another income account: the undo waits for that journal
    line, other = _income_line(eng, first)
    journal = _play(eng, owner, "recategorize_transaction", {"voucher": first, "line": line, "account": other},
                    monkeypatch, "2026-11-06")["data"]["number"]
    refused = _refuse(eng, owner, "reverse_credit_note", {"credit_note": first}, monkeypatch, "2026-11-06")
    assert refused["code"] == "moved_by_journal", refused
    assert journal in refused["text"], refused["text"]

    # the journal undone, its move no longer stands: the note can be undone
    _play(eng, owner, "reverse_journal", {"journal": journal}, monkeypatch, "2026-11-07")
    _play(eng, owner, "reverse_credit_note", {"credit_note": first}, monkeypatch, "2026-11-08")
    assert _state(eng, number) == (Decimal("110.00"), "submitted")
    again = _refuse(eng, owner, "reverse_credit_note", {"credit_note": first}, monkeypatch, "2026-11-08")
    assert again["code"] == "already_reversed", again

    # a new note of the same 1 takes back the price and its tax, as the first did
    second = _play(eng, owner, "create_credit_note", {"invoice": number,
                                                      "items": [{"item": "Motor Housing Unit", "quantity": "1"}]},
                   monkeypatch, "2026-11-10")["data"]["number"]
    assert _note_total(eng, second) == Decimal("110.00")
    assert _state(eng, number) == (Decimal("0.00"), "credited")
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    assert _collected(eng, owner, "2026-11-01", "2026-11-30") == "0.00"
    assert _ledger_owes(eng) == Decimal("0.00")


def test_an_undone_discount_leaves_the_statement_as_it_leaves_the_ledger(engine, monkeypatch):
    """An invoice of 500.00 with a discount of 50.00: the statement and the ledger close at 450.00; the discount
    undone, both close at 500.00 and the statement no longer lists the discount."""
    eng, owner = engine, door.person(engine)
    number = _invoice(eng, owner, monkeypatch, "5", "2026-11-02")
    _play(eng, owner, "apply_invoice_discount", {"invoice": number, "amount": "50.00"}, monkeypatch, "2026-11-05")
    assert _state(eng, number) == (Decimal("450.00"), "partly_paid")
    before = _statement(eng, owner, monkeypatch, "2026-11-15")
    assert (before["closing"], before["discounts"]) == ("450.00", "50.00"), before
    assert [(r["number"], r["amount"]) for r in before["rows"]] == [(number, "500.00"), (number, "-50.00")]
    assert _ledger_owes(eng) == Decimal("450.00")

    _play(eng, owner, "reverse_discount", {"invoice": number}, monkeypatch, "2026-11-10")
    assert _state(eng, number) == (Decimal("500.00"), "submitted")
    after = _statement(eng, owner, monkeypatch, "2026-11-15")
    assert after["closing"] == "500.00" and "discounts" not in after, after
    assert [(r["number"], r["amount"]) for r in after["rows"]] == [(number, "500.00")]
    assert _ledger_owes(eng) == Decimal("500.00")
