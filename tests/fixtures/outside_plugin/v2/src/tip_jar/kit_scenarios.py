"""The kit's scenarios for the tip jar: one function per write.

Each function takes the books and returns the card's arguments with the
owner's words. The thank scenario records a fresh tip first, so every play
thanks a tip that was not thanked yet. The upgrade case writes one tip row
against the first revision's columns, with its posting; the kit runs the
branch to its head and the row is still there, with no note.
"""
from decimal import Decimal

from erpclaw_core import approvals, ledger
from erpclaw_core.accounts import find_account
from erpclaw_core.common import company_ctx, new_id, now
from erpclaw_core.numbering import next_number
from erpclaw_core.plugins import REGISTRY

from . import tables as t


def _recorded_tip_number(engine) -> str:
    contract = REGISTRY.contracts["tip_jar_record_tip"]
    card = approvals.propose(engine, contract,
                             {"amount": "25.00", "cash_account": "Bank", "income_account": "Sales"},
                             owner_words="Record a tip of 25.00 received in cash.")
    assert card.status == "card", (card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    return out.data["number"]


def record_tip_scenario(engine):
    return ({"amount": "25.00", "cash_account": "Bank", "income_account": "Sales"},
            "Record a tip of 25.00 received in cash.")


def thank_tip_scenario(engine):
    number = _recorded_tip_number(engine)
    return ({"tip": number}, f"Thank the giver of tip {number}.")


KIT_SCENARIOS = {"tip_jar_record_tip": record_tip_scenario,
                 "tip_jar_thank_tip": thank_tip_scenario}


def write_tip_at_first_revision(engine) -> None:
    """One tip row with the first revision's columns only (no note), and its two lines."""
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        cash = find_account(ctx, "Bank")
        income = find_account(ctx, "Sales")
        tip_id = new_id()
        conn.execute(t.tip.insert().values(
            id=tip_id, company_id=ctx.company_id, number=next_number(ctx, "TIP", ctx.today),
            received_on=ctx.today, account_id=cash["id"], income_id=income["id"], thanked=False,
            operation_key=new_id(), created_at=now()))
        amount = Decimal("25.00")
        ledger.post(ctx, ctx.today, "tip_jar_tip", tip_id,
                    [ledger.Line(cash["id"], debit=amount), ledger.Line(income["id"], credit=amount)])


KIT_UPGRADES = [("tip_jar_0001", write_tip_at_first_revision)]
