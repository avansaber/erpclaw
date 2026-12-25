"""Money scenarios for the entries the bank plugin posts: the entry of a bank line, and the entry that takes an
old check off the list."""

CSV = "date,amount,description,reference\n2026-10-05,-45.50,Office supplies,SEED-9\n"


def post_line_entry(request, engine):
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts["import_statement"],
                             {"account": "1100", "file_name": "october.csv",
                              "content": CSV})
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out
    return ({"account": "1100", "statement": "october.csv", "line_no": 1,
             "entry_kind": "expense", "to_account": "6300"},
            "Post the 45.50 office supplies line from october.csv as an expense.")


def clear_bank_item(request, engine):
    from datetime import date
    from decimal import Decimal

    from sqlalchemy import select

    from erpclaw_bank import tables as t
    from erpclaw_core import models as m
    from erpclaw_core.common import new_id, now

    with engine.begin() as conn:
        company_id = conn.execute(select(m.company.c.id)).scalar_one()
        account_id = conn.execute(select(m.account.c.id).where(
            m.account.c.company_id == company_id, m.account.c.number == "1100")).scalar_one()
        conn.execute(t.old_item.insert().values(
            id=new_id(), company_id=company_id, account_id=account_id, currency="USD", day=date(2000, 1, 1),
            number="881", amount=Decimal("-400.00"), posting_id=None, books_line_no=None, operation_key=None,
            created_at=now()))
    return ({"account": "1100", "item": "old.1", "to_account": "2310"},
            "Take old check 881 of 400.00 off the list, booked to 2310.")


MONEY_SCENARIOS = {"post_line_entry": post_line_entry, "clear_bank_item": clear_bank_item}
