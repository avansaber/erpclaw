"""No-money scenario for the chart file import."""

from __future__ import annotations


def import_chart(request, engine):
    from datetime import date
    from decimal import Decimal

    from erpclaw_core import ledger
    from erpclaw_core.common import company_ctx, new_id

    from move_in_support import hold_csv

    with engine.begin() as conn:
        ctx = company_ctx(conn)
        debit = ledger.account_by_number(ctx, "6300")["id"]
        credit = ledger.account_by_number(ctx, "1100")["id"]
        ledger.post(ctx, date(2026, 10, 26), "journal", f"chart-seed-{new_id()[:8]}",
                    [ledger.Line(debit, debit=Decimal("10.00")),
                     ledger.Line(credit, credit=Decimal("10.00"))])
    hold_csv(engine, "owner", "chart.csv",
             b"number,name,root,role,group,parent,frozen\n"
             b"1520,Lathe,asset,,false,1000,false\n")
    return ({"file": "chart.csv", "mode": "add"}, "Load chart.csv into the chart.")


NO_MONEY_SCENARIOS = {"import_chart": import_chart}
