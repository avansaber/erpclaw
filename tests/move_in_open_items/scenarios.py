"""Money scenarios for the open-items imports: one invoice, one bill, each through its card."""
from __future__ import annotations

INVOICE_MAP = {"Cust": "customer", "Old": "old_number", "Orig": "original_date",
               "Due": "due_date", "Amt": "open_amount"}
BILL_MAP = {"supplier": "supplier", "old_number": "old_number", "original_date": "original_date",
            "due_date": "due_date", "open_amount": "open_amount"}


def import_movein_open_invoices(request, engine):
    from erpclaw_core import masters, uploads
    from erpclaw_core.common import company_ctx

    with engine.begin() as conn:
        ctx = company_ctx(conn)
        if not any(row["name"] == "Acme Corporation" for row in masters.customers(ctx)):
            masters.create_party(ctx, "customer", "Acme Corporation")
        uploads.hold(ctx, "owner", "scenario-invoices.csv",
                     b"Cust,Old,Orig,Due,Amt\nAcme Corporation,QB-901,2025-12-18,2026-01-17,120.00\n")
    return ({"file": "scenario-invoices.csv", "source": "spreadsheet", "column_map": dict(INVOICE_MAP)},
            "Import one open invoice from scenario-invoices.csv.")


def import_movein_open_bills(request, engine):
    from erpclaw_core import masters, uploads
    from erpclaw_core.common import company_ctx

    with engine.begin() as conn:
        ctx = company_ctx(conn)
        if not any(row["name"] == "Pied Piper Parts" for row in masters.suppliers(ctx)):
            masters.create_party(ctx, "supplier", "Pied Piper Parts")
        uploads.hold(ctx, "owner", "scenario-bills.csv",
                     b"supplier,old_number,original_date,due_date,open_amount\n"
                     b"Pied Piper Parts,B-901,2025-12-18,2026-01-17,75.50\n")
    return ({"file": "scenario-bills.csv", "source": "spreadsheet", "column_map": dict(BILL_MAP)},
            "Import one open bill from scenario-bills.csv.")


MONEY_SCENARIOS = {"import_movein_open_invoices": import_movein_open_invoices,
                   "import_movein_open_bills": import_movein_open_bills}
