"""The undo of a sales document leaves its bank line, as the undo of a payment, a journal entry, an expense or a
transfer does.

On the demo books (Stark Manufacturing, today 26 Oct 2026), 1100 Bank holds the six demo payments:
2,800.00 + 2,100.00 + 1,800.00 + 1,400.00 + 2,130.00 + 1,000.00 = 11,230.00. Hooli pays 300.00 into it on 5 Oct
and is refunded 120.00 from it on 12 Oct, so October's statement (+300.00, -120.00) reconciles at
11,230.00 + 300.00 - 120.00 = 11,410.00, each line matched to its document.

A credit note, a discount and a write-off (no bank line matches them) are undone as before: no bank row moves.
The refund's undo card names the bank line; after the undo its statement line is unmatched again, its link is
gone and kept in the audit log with the refund's number, and the reconciled statement is back to draft with its
run removed. The payment's line stays matched.
"""
from __future__ import annotations

import json
from decimal import Decimal

from sqlalchemy import select

from erpclaw_bank import tables as bt
from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_sales import tables as t

OCTOBER = ("date,amount,description,reference\n"
           "2026-10-05,300.00,Hooli payment,HOOLI-1\n"
           "2026-10-12,-120.00,Hooli refund,HOOLI-2\n")


def _play(eng, owner, action, fields):
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _rows(card):
    return {r["label"]: r["value"] for r in card["rows"]}


def _bank(eng):
    """Every bank row the undo may touch, and the audit rows of an unlink."""
    with eng.connect() as conn:
        links = [dict(r) for r in conn.execute(select(bt.link).order_by(bt.link.c.id)).mappings()]
        runs = [dict(r) for r in conn.execute(select(bt.run).order_by(bt.run.c.id)).mappings()]
        statement = dict(conn.execute(select(bt.statement)).mappings().one())
        lines = [dict(r) for r in conn.execute(select(bt.statement_line).order_by(
            bt.statement_line.c.line_no)).mappings()]
        audits = [dict(r) for r in conn.execute(select(m.audit_log).where(
            m.audit_log.c.action == "unlink_voucher").order_by(m.audit_log.c.at)).mappings()]
    return {"links": links, "runs": runs, "statement": statement, "lines": lines, "audits": audits}


def _one(eng, table, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(table).where(table.c.number == number)).mappings().one())


def _posting_id(eng, voucher_type, voucher_id):
    with eng.connect() as conn:
        return conn.execute(select(m.posting.c.id).where(
            m.posting.c.voucher_type == voucher_type, m.posting.c.voucher_id == voucher_id)).scalar_one()


def test_an_undone_refund_unmatches_its_bank_line_and_the_other_undos_touch_none(engine):
    """A document matched to a bank line, then undone: the card names the line, the line is unmatched after.
    A document with no bank line is undone as before."""
    owner = door.person(engine)
    _, paid = _play(engine, owner, "record_payment",
                    {"customer": "Hooli", "amount": "300.00", "date": "2026-10-05", "account": "1100"})
    _, refunded = _play(engine, owner, "refund_customer",
                        {"customer": "Hooli", "amount": "120.00", "date": "2026-10-12", "account": "1100"})
    payment, refund = paid["data"]["number"], refunded["data"]["number"]
    assert _one(engine, t.payment, payment)["unallocated"] == Decimal("180.00")

    # An invoice of 10 x Copper Wire at 28.00 = 280.00; a credit note of 2 (56.00), a discount of 20.00 and a
    # write-off of 50.00 leave 280.00 - 56.00 - 20.00 - 50.00 = 154.00.
    _, made = _play(engine, owner, "create_invoice",
                    {"customer": "Initech", "items": [{"item": "Copper Wire", "quantity": "10"}]})
    invoice = made["data"]["number"]
    _, credited = _play(engine, owner, "create_credit_note",
                        {"invoice": invoice, "items": [{"item": "Copper Wire", "quantity": "2"}]})
    _play(engine, owner, "apply_invoice_discount", {"invoice": invoice, "amount": "20.00"})
    _play(engine, owner, "write_off_invoice", {"invoice": invoice, "amount": "50.00"})
    assert _one(engine, t.invoice, invoice)["outstanding"] == Decimal("154.00")

    _play(engine, owner, "import_statement", {"account": "1100", "file_name": "october.csv", "content": OCTOBER})
    _, reconciled = _play(engine, owner, "reconcile_account", {
        "account": "1100", "statement": "october.csv", "statement_date": "2026-10-26",
        "closing_balance": "11410.00"})
    assert reconciled["data"]["difference"] == "0.00", reconciled
    before = _bank(engine)
    assert before["statement"]["status"] == "reconciled"
    assert [ln["status"] for ln in before["lines"]] == ["matched", "matched"]
    assert len(before["links"]) == 2 and len(before["runs"]) == 1 and before["audits"] == []

    # No bank line matches a write-off, a discount or a credit note: each undo leaves every bank row as it was.
    for action in ("reverse_write_off", "reverse_discount"):
        card, _ = _play(engine, owner, action, {"invoice": invoice})
        assert "goes back to unmatched" in _rows(card)["Bank line"], card
        assert _bank(engine) == before, action
    _play(engine, owner, "reverse_credit_note", {"credit_note": credited["data"]["number"]})
    assert _bank(engine) == before
    inv = _one(engine, t.invoice, invoice)
    assert (inv["outstanding"], inv["status"]) == (Decimal("280.00"), "submitted")

    # The refund is matched to statement line 2: its undo card names the bank line, and its commit unlinks it.
    refund_row = _one(engine, t.refund, refund)
    refund_posting = _posting_id(engine, "sales_refund", refund_row["id"])
    line_of = {ln["id"]: ln["line_no"] for ln in before["lines"]}
    gone = [ln for ln in before["links"] if ln["posting_id"] == refund_posting]
    kept = [ln for ln in before["links"] if ln["posting_id"] != refund_posting]
    assert [line_of[ln["statement_line_id"]] for ln in gone] == [2]
    card, _ = _play(engine, owner, "reverse_refund", {"refund": refund})
    rows = _rows(card)
    assert rows["Refund"] == refund
    assert rows["Bank line"] == ("If a bank statement line is matched to it, that line goes back to unmatched, "
                                 "and a reconciled statement reopens.")

    after = _bank(engine)
    assert after["links"] == kept
    assert [ln["status"] for ln in after["lines"]] == ["matched", "unmatched"]
    assert after["statement"]["status"] == "draft"
    assert after["runs"] == []
    by_type = {a["document_type"]: a for a in after["audits"]}
    assert set(by_type) == {"bank_line_link", "bank_reconcile_run"} and len(after["audits"]) == 2
    assert by_type["bank_line_link"]["document_id"] == gone[0]["id"]
    assert by_type["bank_reconcile_run"]["document_id"] == before["runs"][0]["id"]
    for audit in after["audits"]:
        assert json.loads(audit["detail"])["number"] == refund
    # The undo itself is as before: the payment has its credit back.
    assert _one(engine, t.payment, payment)["unallocated"] == Decimal("300.00")
