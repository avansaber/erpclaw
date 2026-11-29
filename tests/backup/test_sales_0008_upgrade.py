"""Books that hold customer payments upgrade through sales_0008.

sales_0008 backfills the new functional columns. `sales_payment_allocation`
is append-only since sales_0001, so the backfill must set that table's guard
aside for its one statement and leave the guard standing afterwards.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from backup_support import snapshot, upgradeable_books
from erpclaw_core import backup_reflect as br
from erpclaw_core.common import Ctx
from erpclaw_core.migrate import applied_revisions, core_head, upgrade
from erpclaw_sales import refunds
from erpclaw_sales import service as s


def _overpay_and_refund(engine) -> None:
    """Unallocated credit on a customer whose invoices are all paid, then a
    part refund of it, through the sales service."""
    with engine.begin() as conn:
        customer = dict(conn.execute(text("SELECT * FROM party WHERE name = 'Acme Corporation'"))
                         .mappings().one())
        ctx = Ctx(conn, customer["company_id"], "Stark Manufacturing", "USD", date(2026, 10, 26),
                  actor="test")
        s.record_payment(ctx, s.plan_payment(ctx, customer, Decimal("100.00"), date(2026, 10, 20),
                                             oldest_first=True, method="bank transfer"))
        refunds.apply_refund(ctx, refunds.plan_refund(ctx, "Acme Corporation", Decimal("40.00"),
                                                      None, None, None, date(2026, 10, 21)))


def test_books_with_allocations_and_a_refund_upgrade_through_sales_0008(engine):
    _overpay_and_refund(engine)
    upgradeable_books(engine, core_head(), "sales_0007", br.chains()[1]["stock"][0])
    before = snapshot(engine)
    for table in ("sales_invoice", "sales_payment", "sales_payment_allocation",
                  "sales_refund", "sales_refund_allocation"):
        assert before[table], table
    with engine.begin() as conn:
        upgrade(conn, "sales@head")
    sales_head = br.chains()[1]["sales"][0]
    with engine.connect() as conn:
        assert sales_head in applied_revisions(conn)
    after = snapshot(engine)
    for name, rows in before.items():
        if name in ("alembic_version", "plugin_install"):
            continue
        assert len(after[name]) == len(rows), name
        # Every original column, including every amount, kept byte for byte.
        assert [{k: row[k] for k in old} for old, row in zip(rows, after[name])] == rows, name
    # The backfill: old rows are home-only, so the rate stays null and the
    # functional columns equal the stored currency and amounts.
    for row in after["sales_invoice"]:
        assert (row["rate"], row["functional_currency"], row["functional_total"],
                row["functional_outstanding"]) == (
            None, row["currency"], row["total"], row["outstanding"])
    for row in after["sales_payment"]:
        assert row["rate"] is None
    for row in after["sales_payment_allocation"]:
        assert row["functional_amount"] == row["amount"]
    # The guard stands: any UPDATE of an allocation is still refused.
    with engine.begin() as conn:
        with pytest.raises(DBAPIError, match="sales_payment_allocation: UPDATE refused"):
            conn.execute(text("UPDATE sales_payment_allocation SET functional_amount = functional_amount"))
