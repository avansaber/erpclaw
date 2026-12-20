"""Look up the posted books amounts by account and optional tag value."""
from sqlalchemy import select

from erpclaw_core import models
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import call_service
from tests.budgets.scenarios import save


def _sum(engine, number, tag=None):
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        account = conn.scalar(select(models.account.c.id).where(models.account.c.number == number,
                                                               models.account.c.company_id == ctx.company_id))
        fields = {"from": "2025-01-01", "to": "2025-12-31", "account_ids": [account]}
        if tag:
            fields["tag_value_id"] = conn.scalar(select(models.dimension_value.c.id).where(
                models.dimension_value.c.company_id == ctx.company_id, models.dimension_value.c.name == tag))
        row, = call_service(ctx, "projects", "reports.account_sums", fields)["rows"]
        assert row["requested_id"] == account
        return row["number"], row["debit"], row["credit"]


def test_sums_leave_out_the_closing_entry_and_follow_a_merge(base_books):
    """1. Request either end of the merge on closed books."""
    save(base_books, "add_account", number="6190", parent="6000", name="Mail")
    for number, amount in (("6190", "30"), ("6100", "50")):
        save(base_books, "record_expense", account=number, amount=amount, date="2025-09-13")
    save(base_books, "merge_accounts", source="6190", target="6100")
    save(base_books, "lock_periods", through="2025-12-31")
    save(base_books, "close_year", year=2025)
    assert _sum(base_books, "6190") == _sum(base_books, "6100") == ("6100", "80.00", "0.00")


def test_a_tag_value_counts_only_its_lines(base_books):
    """2. Stored tag values select their own lines."""
    save(base_books, "add_dimension_kind", name="Department")
    for name in ("Sales", "Ops"):
        save(base_books, "add_dimension_value", kind="Department", name=name)
    for name, amount in (("Sales", "30"), ("Ops", "50"), (None, "20")):
        save(base_books, "record_expense", account="6100", amount=amount, date="2025-09-13",
             dimensions={"Department": name} if name else {})
    assert _sum(base_books, "6100", "Sales") == ("6100", "30.00", "0.00")
    assert _sum(base_books, "6100") == ("6100", "100.00", "0.00")
