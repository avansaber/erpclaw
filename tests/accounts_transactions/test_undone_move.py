"""A move that was undone no longer counts, and a reversed entry's line is not moved.

Through the door on the demo books, one expense of 120.00 on 6100 Rent, paid from 1100 Bank:

1. The expense's line is moved to 6200 by a journal, and that journal is undone. 6100 holds the 120.00 again.
2. The undone journal's line 2 (the 120.00 debit on 6200) is refused: the journal is reversed, so moving its
   line would take 6200 to -120.00 while 6300 gets 120.00 and 6100 keeps its 120.00.
3. The expense's line moves to 6300 from where it stands: 6100 = 0, 6200 = 0, 6300 = 120.00.
4. That new move stands, so a third move of the line names it (not the undone one), and the expense's undo
   names it too.
5. Once the new move and the expense are undone, the expense's line is refused as reversed, and every account
   is back where it started.
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import func, select

from erpclaw_core import door
from erpclaw_core import models as m

EXPENSE_DATE = "2026-10-20"
ACCOUNTS = ("6100", "6200", "6300", "1100")


def _play(engine, owner, action, fields):
    card = door.act(engine, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _refuse(engine, owner, action, fields):
    out = door.act(engine, action, fields, owner)
    assert out["kind"] == "refusal", out
    return out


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


def test_an_undone_move_frees_the_line_and_a_reversed_entry_stays_put(engine):
    """Covers the expense of 120.00 moved to 6200, the move undone, then moved to 6300."""
    owner = door.person(engine)
    start = _balances(engine)

    def moved() -> dict[str, Decimal]:
        now = _balances(engine)
        return {number: now[number] - start[number] for number in ACCOUNTS}

    _, recorded = _play(engine, owner, "record_expense",
                        {"amount": "120.00", "account": "6100", "paid_from": "1100", "date": EXPENSE_DATE})
    expense = recorded["data"]["number"]

    # 1. Moved to 6200 by a journal, and that journal undone.
    _, first = _play(engine, owner, "recategorize_transaction", {"voucher": expense, "line": 1, "account": "6200"})
    undone = first["data"]["number"]
    _play(engine, owner, "reverse_journal", {"journal": undone})
    assert moved() == {"6100": Decimal("120.00"), "6200": Decimal("0"), "6300": Decimal("0"),
                       "1100": Decimal("-120.00")}

    # 2. The undone journal's line is not moved, and nothing is posted.
    before = _postings(engine)
    refused = _refuse(engine, owner, "recategorize_transaction", {"voucher": undone, "line": 2, "account": "6300"})
    assert refused["code"] == "already_reversed", refused
    assert refused["text"] == f"{undone} is already reversed, so its lines are not moved.", refused["text"]
    assert _postings(engine) == before

    # 3. The expense's line moves again, from where it stands.
    card, second = _play(engine, owner, "recategorize_transaction",
                         {"voucher": expense, "line": 1, "account": "6300"})
    rows = {r["label"]: r["value"] for r in card["rows"]}
    assert rows["Line"] == "120.00 debit on 6100 Rent", rows
    assert rows["New account"] == "6300 Office Supplies", rows
    standing = second["data"]["number"]
    assert standing != undone
    assert moved() == {"6100": Decimal("0"), "6200": Decimal("0"), "6300": Decimal("120.00"),
                       "1100": Decimal("-120.00")}

    # 4. The standing move is the one named, by a third move and by the expense's undo.
    refused = _refuse(engine, owner, "recategorize_transaction", {"voucher": expense, "line": 1, "account": "6200"})
    assert refused["code"] == "already_recategorized", refused
    assert refused["text"] == (f"{expense} line 1 was already moved by {standing}. "
                               f"Recategorize {standing} line 2 instead."), refused["text"]
    refused = _refuse(engine, owner, "reverse_expense", {"expense": expense})
    assert refused["code"] == "moved_by_journal", refused
    assert standing in refused["text"] and undone not in refused["text"], refused["text"]

    # 5. Undo the move, then the expense: its line is reversed, and nothing is left anywhere.
    _play(engine, owner, "reverse_journal", {"journal": standing})
    _play(engine, owner, "reverse_expense", {"expense": expense})
    before = _postings(engine)
    refused = _refuse(engine, owner, "recategorize_transaction", {"voucher": expense, "line": 1, "account": "6200"})
    assert refused["code"] == "already_reversed", refused
    assert refused["text"] == f"{expense} is already reversed, so its lines are not moved.", refused["text"]
    assert _postings(engine) == before
    assert moved() == {number: Decimal("0") for number in ACCOUNTS}
