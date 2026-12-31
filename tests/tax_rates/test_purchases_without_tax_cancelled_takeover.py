"""A cancelled bill that took over goods received adds nothing to the purchases without a tax.

A bill that took over the payable of goods received posts nothing of its own, so it counts only while it stands.
The rows come from the purchases service; the posting days are set here, so the test names what it reads.
"""
from decimal import Decimal

from erpclaw_core.common import company_ctx
from erpclaw_tax import report


def _row(voucher_id, status, total):
    return {"voucher_type": "supplier_bill", "voucher_id": voucher_id, "status": status, "total": total,
            "currency": "USD", "posting_date": "2026-10-21"}


def test_only_the_takeover_bill_that_stands_counts(engine, monkeypatch):
    rows = [_row("bill-cancelled", "cancelled", "100.00"), _row("bill-standing", "submitted", "40.00")]
    monkeypatch.setattr(report, "call_service", lambda ctx, plugin, name, args: {"rows": rows})
    monkeypatch.setattr(report, "_posting_days", lambda ctx: (set(), {}))  # neither posted a line of its own
    with engine.connect() as conn:
        assert report.purchases_without_tax(company_ctx(conn)) == Decimal("40.00")
