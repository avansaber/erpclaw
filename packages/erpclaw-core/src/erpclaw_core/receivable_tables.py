"""Core customer opening receivables and their runtime policy."""
from sqlalchemy import CheckConstraint, Column, Date, DateTime, ForeignKey, ForeignKeyConstraint, Integer, String, Table, UniqueConstraint
from .db import MoneyText, Runtime, metadata, scale_check, sign_check

def _amount(table, column, sign):
    return [CheckConstraint(scale_check(column, "currency"), name=f"ck_{table}_{column}_scale"),
            CheckConstraint(sign_check(column, sign), name=f"ck_{table}_{column}_sign")]

def _quoted(values):
    return ",".join(f"'{v}'" for v in values)

customer_opening_receivable = Table(
    "customer_opening_receivable", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("customer_id", String(36), nullable=False),
    Column("source_type", String(40), nullable=False),
    Column("source_id", String(36), nullable=False),
    Column("source_number", String(30), nullable=False),
    Column("posting_date", Date, nullable=False),
    Column("currency", String(3), ForeignKey("currency.code"), nullable=False),
    Column("amount", MoneyText, nullable=False),
    Column("outstanding", MoneyText, nullable=False),
    Column("status", String(10), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("posting_id", String(36)),
    Column("control_line_no", Integer),
    Column("source_voucher_id", String(36)),
    Column("opening_sequence", Integer),
    Column("old_reference", String(200)),
    Column("due_date", Date),
    ForeignKeyConstraint(["company_id", "posting_id"], ["posting.company_id", "posting.id"],
                         name="fk_customer_opening_receivable_posting"),
    ForeignKeyConstraint(["posting_id", "control_line_no"], ["ledger_entry.posting_id", "ledger_entry.line_no"],
                         name="fk_customer_opening_receivable_control"),
    CheckConstraint("source_type = 'opening' and posting_id is not null and control_line_no is not null "
                    "and control_line_no > 0 and source_voucher_id is not null "
                    "and opening_sequence is not null and opening_sequence > 0", name="ck_customer_opening_link"),
    ForeignKeyConstraint(["company_id", "customer_id"], ["party.company_id", "party.id"],
                         name="fk_customer_opening_receivable_customer"),
    UniqueConstraint("company_id", "id", "currency", name="uq_customer_opening_receivable_currency_key"),
    UniqueConstraint("company_id", "source_type", "source_id", name="uq_customer_opening_receivable_source"),
    CheckConstraint(f"status in ({_quoted(('open', 'paid'))})", name="ck_customer_opening_receivable_status"),
    *_amount("customer_opening_receivable", "amount", "positive"),
    *_amount("customer_opening_receivable", "outstanding", "not_negative"),
    CheckConstraint("outstanding::numeric <= amount::numeric", name="ck_customer_opening_receivable_within_amount"),
    CheckConstraint("(status = 'open') = (outstanding::numeric > 0)", name="ck_customer_opening_receivable_open_owes"),
    info={"owner": "core", "runtime": Runtime(insert=True, update=("outstanding", "status"))},
)

