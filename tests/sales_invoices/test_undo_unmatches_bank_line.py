"""The undo of a sales document leaves its bank line only in an open month, as the undo of a payment, a journal
entry, an expense or a transfer does.

On the demo books (Stark Manufacturing, today 26 Oct 2026), 1100 Bank holds the six demo payments:
2,800.00 + 2,100.00 + 1,800.00 + 1,400.00 + 2,130.00 + 1,000.00 = 11,230.00. Hooli pays 300.00 into it on 5 Oct
and is refunded 120.00 from it on 12 Oct, so October's statement (+300.00, -120.00) reconciles at
11,230.00 + 300.00 - 120.00 = 11,410.00, each line matched to its document.

A credit note, a discount and a write-off (no bank line matches them) are undone as before: no bank row moves.
The refund's undo card says what an undo does to a bank line. The October statement is closed, so a closing counts
the refund's line: the pair, the statement and its closing stay, and nothing is deleted. A draft statement that
the refund is paired in is different: its pair goes and the line is open again, the deleted row is kept in the
audit log with the refund's number. The payment's line stays matched.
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
        assert "A closed statement stays closed" in _rows(card)["Bank line"], card
        assert _bank(engine) == before, action
    _play(engine, owner, "reverse_credit_note", {"credit_note": credited["data"]["number"]})
    assert _bank(engine) == before
    inv = _one(engine, t.invoice, invoice)
    assert (inv["outstanding"], inv["status"]) == (Decimal("280.00"), "submitted")

    # The refund is paired with statement line 2 in a closed statement: the undo card says so, and the commit
    # leaves every bank row as it was.
    card, _ = _play(engine, owner, "reverse_refund", {"refund": refund})
    rows = _rows(card)
    assert rows["Refund"] == refund
    assert rows["Bank line"] == ("If a bank line is paired with it: in an open month that line is open again. "
                                 "A closed statement stays closed, and this undo waits on the list.")
    assert _bank(engine) == before
    # The undo itself is as before: the payment has its credit back.
    assert _one(engine, t.payment, payment)["unallocated"] == Decimal("300.00")


def test_an_undone_refund_in_a_draft_statement_leaves_its_bank_line(engine):
    """No closing counts the line of a draft statement: the pair goes, the line is open again with its rest."""
    owner = door.person(engine)
    _play(engine, owner, "record_payment",
          {"customer": "Hooli", "amount": "300.00", "date": "2026-10-05", "account": "1100"})
    _, refunded = _play(engine, owner, "refund_customer",
                        {"customer": "Hooli", "amount": "120.00", "date": "2026-10-12", "account": "1100"})
    refund = refunded["data"]["number"]
    _play(engine, owner, "import_statement", {"account": "1100", "file_name": "october.csv", "content": OCTOBER})
    # A closing balance that does not fit leaves the statement a draft, with its pairs.
    _, reconciled = _play(engine, owner, "reconcile_account", {
        "account": "1100", "statement": "october.csv", "statement_date": "2026-10-26",
        "closing_balance": "11400.00"})
    assert reconciled["data"]["difference"] != "0.00", reconciled
    before = _bank(engine)
    assert before["statement"]["status"] == "draft" and before["runs"] == []
    assert [ln["status"] for ln in before["lines"]] == ["matched", "matched"]
    refund_posting = _posting_id(engine, "sales_refund", _one(engine, t.refund, refund)["id"])
    gone = [ln for ln in before["links"] if ln["posting_id"] == refund_posting]
    kept = [ln for ln in before["links"] if ln["posting_id"] != refund_posting]
    assert len(gone) == 1
    _play(engine, owner, "reverse_refund", {"refund": refund})
    after = _bank(engine)
    assert after["links"] == kept
    assert [ln["status"] for ln in after["lines"]] == ["matched", "unmatched"]
    assert after["statement"]["status"] == "draft" and after["runs"] == []
    assert len(after["audits"]) == 1 and after["audits"][0]["document_type"] == "bank_line_link"
    assert after["audits"][0]["document_id"] == gone[0]["id"]
    assert json.loads(after["audits"][0]["detail"])["number"] == refund
