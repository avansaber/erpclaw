"""No-money scenarios for import_statement and remove_statement."""

CSV = "date,amount,description,reference\n2026-01-05,270.00,Bright Dental payment,PAY-7\n"


def import_statement(request, engine):
    return ({"account": "1100", "file_name": "january.csv", "content": CSV},
            "Import january.csv into 1100.")


def remove_statement(request, engine):
    import hashlib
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
        sid = new_id()
        conn.execute(t.statement.insert().values(
            id=sid, company_id=company_id, account_id=account_id, name="march.csv",
            format="csv", currency="USD", statement_date=date(2026, 3, 31),
            start_balance=None, end_balance=None, total_amount=Decimal("10.00"),
            line_count=1, file_sha256=hashlib.sha256(sid.encode()).hexdigest(),
            status="draft", operation_key=None, created_at=now()))
        conn.execute(t.statement_line.insert().values(
            id=new_id(), company_id=company_id, statement_id=sid, currency="USD",
            line_no=1, line_date=date(2026, 3, 5), amount=Decimal("10.00"),
            description="Scenario", number=None, reference=None, party_id=None,
            status="unmatched", ofx_info="{}"))
    return ({"account": "1100", "statement": "march.csv"},
            "Remove march.csv from 1100.")


NO_MONEY_SCENARIOS = {"import_statement": import_statement, "remove_statement": remove_statement}
