"""No-money scenarios for reconcile_account and reopen_statement."""

import hashlib
from datetime import date
from decimal import Decimal

from sqlalchemy import select


def reconcile_account(request, engine):
    from erpclaw_bank import tables as t
    from erpclaw_core import models as m
    from erpclaw_core.common import new_id, now

    with engine.begin() as conn:
        company_id = conn.execute(select(m.company.c.id)).scalar_one()
        account_id = conn.execute(select(m.account.c.id).where(
            m.account.c.company_id == company_id, m.account.c.number == "1100")).scalar_one()
        sid = new_id()
        conn.execute(t.statement.insert().values(
            id=sid, company_id=company_id, account_id=account_id, name="january.csv",
            format="csv", currency="USD", statement_date=date(2026, 1, 31),
            start_balance=None, end_balance=None, total_amount=Decimal("10.00"),
            line_count=1, file_sha256=hashlib.sha256(sid.encode()).hexdigest(),
            status="draft", operation_key=None, created_at=now()))
        conn.execute(t.statement_line.insert().values(
            id=new_id(), company_id=company_id, statement_id=sid, currency="USD",
            line_no=1, line_date=date(2026, 1, 5), amount=Decimal("10.00"),
            description="Scenario", number=None, reference=None, party_id=None,
            status="unmatched", ofx_info="{}"))
    return ({"account": "1100", "statement": "january.csv",
             "statement_date": "2026-01-31", "closing_balance": "0.00"},
            "Reconcile 1100 against january.csv.")


def reopen_statement(request, engine):
    from erpclaw_bank import tables as t
    from erpclaw_core import models as m
    from erpclaw_core.common import new_id, now

    with engine.begin() as conn:
        company_id = conn.execute(select(m.company.c.id)).scalar_one()
        account_id = conn.execute(select(m.account.c.id).where(
            m.account.c.company_id == company_id, m.account.c.number == "1100")).scalar_one()
        sid = new_id()
        conn.execute(t.statement.insert().values(
            id=sid, company_id=company_id, account_id=account_id, name="january.csv",
            format="csv", currency="USD", statement_date=date(2026, 1, 31),
            start_balance=None, end_balance=None, total_amount=Decimal("0.00"),
            line_count=0, file_sha256=hashlib.sha256(sid.encode()).hexdigest(),
            status="reconciled", operation_key=None, created_at=now()))
        conn.execute(t.run.insert().values(
            id=new_id(), company_id=company_id, account_id=account_id, statement_id=sid, currency="USD",
            statement_date=date(2026, 1, 31), closing_balance=Decimal("0.00"), difference=Decimal("0.00"),
            lines_to=now(), operation_key=None, created_at=now()))
    return ({"account": "1100", "statement": "january.csv"}, "Open january.csv again.")


NO_MONEY_SCENARIOS = {"reconcile_account": reconcile_account, "reopen_statement": reopen_statement}
