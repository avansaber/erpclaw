"""A bill whose line a journal moved is not cancelled until that journal is undone.

Through the door on the demo books, a bill of 120.00 on 6100 Rent:

1. Its line is moved to 6200 by a journal.
2. cancel_bill is refused, naming the journal, and nothing posts. Without the refusal the mirror would put
   120.00 back on 6100 while the moved 120.00 stays on 6200: 6100 = -120.00 and 6200 = 120.00.
3. Once the journal is undone, the bill cancels, and 6100, 6200 and 2100 are back where they started.
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import func, select

from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_purchases import tables as t

SUPPLIER = "Harbor Leasing"
BILL_DATE = "2026-10-20"
ACCOUNTS = ("6100", "6200", "2100")


def _play(engine, owner, action, fields):
    card = door.act(engine, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _balances(engine) -> dict[str, Decimal]:
    le, a = m.ledger_entry, m.account
    out = {number: Decimal("0") for number in ACCOUNTS}
    with engine.connect() as conn:
        for number, debit, credit in conn.execute(select(a.c.number, le.c.debit, le.c.credit).join(
                le, le.c.account_id == a.c.id).where(a.c.number.in_(ACCOUNTS))):
            out[number] += Decimal(debit) - Decimal(credit)
    return out


def _postings(engine) -> int:
    with engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(m.posting)).scalar_one()


def _status(engine, number) -> str:
    with engine.connect() as conn:
        return conn.execute(select(t.purchase_bill.c.status).where(
            t.purchase_bill.c.number == number)).scalar_one()


def test_a_moved_bill_line_is_undone_first_then_the_bill_cancels(engine):
    """Covers the bill of 120.00 on 6100, moved to 6200, then cancelled."""
    owner = door.person(engine)
    start = _balances(engine)

    def moved() -> dict[str, Decimal]:
        now = _balances(engine)
        return {number: now[number] - start[number] for number in ACCOUNTS}

    _play(engine, owner, "add_supplier", {"name": SUPPLIER})
    _, recorded = _play(engine, owner, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "6100", "amount": "120.00"}], "date": BILL_DATE})
    bill = recorded["data"]["number"]

    # 1. The bill's line is moved to 6200.
    card, journal = _play(engine, owner, "recategorize_transaction", {"voucher": bill, "line": 1, "account": "6200"})
    assert {r["label"]: r["value"] for r in card["rows"]}["Line"] == "120.00 debit on 6100 Rent", card["rows"]
    journal = journal["data"]["number"]
    assert moved() == {"6100": Decimal("0"), "6200": Decimal("120.00"), "2100": Decimal("-120.00")}

    # 2. The cancel is refused, naming the journal, and nothing posts.
    before = _postings(engine)
    refused = door.act(engine, "cancel_bill", {"bill": bill}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "moved_by_journal", refused
    assert refused["text"] == (f"A line of {bill} was moved to another account by journal {journal}. "
                               f"Reverse {journal} first, then cancel {bill}."), refused["text"]
    assert _postings(engine) == before
    assert _status(engine, bill) == "submitted"
    assert moved() == {"6100": Decimal("0"), "6200": Decimal("120.00"), "2100": Decimal("-120.00")}

    # 3. Undo the journal, then the bill cancels and every account is back where it started.
    _play(engine, owner, "reverse_journal", {"journal": journal})
    _, cancelled = _play(engine, owner, "cancel_bill", {"bill": bill})
    assert cancelled["data"] == {"number": bill}, cancelled
    assert _status(engine, bill) == "cancelled"
    assert moved() == {number: Decimal("0") for number in ACCOUNTS}
