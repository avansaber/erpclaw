"""Tables owned by the bank plugin (prefix bank_). Only this plugin writes them.

Created by the plugin's own migration branch (`migrations/versions/`), to the
core books rules: every reference to a company-owned row is a composite key
with `company_id`; one GL account serves at most one bank account; one live
use of an IBAN per company. A statement is one imported file for one bank
account; its lines carry the statement's currency through their key. Statement
money is signed (deposits positive, withdrawals negative), so its columns
carry the currency's scale check and no sign check.
"""
from sqlalchemy import (Boolean, CheckConstraint, Column, Date, DateTime, ForeignKey, ForeignKeyConstraint, Integer,
                        String, Table, Text, UniqueConstraint)

from erpclaw_core.db import APPEND, MoneyText, Runtime, metadata, scale_check

detail = Table(
    "bank_account_detail", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("account_id", String(36), nullable=False),
    Column("bank_name", String(200), nullable=True),
    Column("account_no", String(60), nullable=True),
    Column("iban_compact", String(34), nullable=True),
    Column("iban_display", String(50), nullable=True),
    Column("is_default", Boolean, nullable=False, default=False),
    Column("operation_key", String(36), nullable=True),
    ForeignKeyConstraint(["company_id", "account_id"], ["account.company_id", "account.id"],
                         name="fk_bank_account_detail_account"),
    UniqueConstraint("company_id", "id", name="uq_bank_account_detail_company_id"),
    UniqueConstraint("company_id", "account_id", name="uq_bank_account_detail_account"),
    UniqueConstraint("company_id", "iban_compact", name="uq_bank_account_detail_iban"),
    UniqueConstraint("operation_key", name="uq_bank_account_detail_operation_key"),
)

detail.info["owner"] = "bank"
detail.info["runtime"] = Runtime(insert=True, update=("is_default",))

STATEMENT_FORMATS = "format in ('csv','ofx','qbo')"
STATEMENT_STATUS = "status in ('draft','reconciled','cancelled')"
STATEMENT_LINE_STATUS = "status in ('unmatched','matched')"


def _signed(table: str, column: str) -> CheckConstraint:
    """A signed money column's only check: the currency's exact scale."""
    return CheckConstraint(scale_check(column, "currency"), name=f"ck_{table}_{column}_scale")


statement = Table(
    "bank_statement", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("account_id", String(36), nullable=False),
    Column("name", String(200), nullable=False),
    Column("format", String(3), nullable=False),
    Column("currency", String(3), ForeignKey("currency.code"), nullable=False),
    Column("statement_date", Date, nullable=False),
    Column("start_balance", MoneyText, nullable=True),
    Column("end_balance", MoneyText, nullable=True),
    Column("total_amount", MoneyText, nullable=False),
    Column("line_count", Integer, nullable=False),
    Column("file_sha256", String(64), nullable=False),
    Column("status", String(16), nullable=False),
    Column("operation_key", String(36), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "account_id"], ["account.company_id", "account.id"],
                         name="fk_bank_statement_account"),
    UniqueConstraint("company_id", "id", name="uq_bank_statement_company_id"),
    UniqueConstraint("company_id", "id", "currency", name="uq_bank_statement_currency_key"),
    UniqueConstraint("company_id", "account_id", "file_sha256", name="uq_bank_statement_file"),
    UniqueConstraint("operation_key", name="uq_bank_statement_operation_key"),
    CheckConstraint(STATEMENT_FORMATS, name="ck_bank_statement_format"),
    CheckConstraint(STATEMENT_STATUS, name="ck_bank_statement_status"),
    _signed("bank_statement", "start_balance"),
    _signed("bank_statement", "end_balance"),
    _signed("bank_statement", "total_amount"),
)

statement_line = Table(
    "bank_statement_line", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("statement_id", String(36), nullable=False),
    Column("currency", String(3), nullable=False),
    Column("line_no", Integer, nullable=False),
    Column("line_date", Date, nullable=False),
    Column("amount", MoneyText, nullable=False),
    Column("description", Text, nullable=False),
    Column("number", Text, nullable=True),
    Column("reference", Text, nullable=True),
    Column("party_id", String(36), nullable=True),
    Column("status", String(10), nullable=False),
    Column("ofx_info", Text, nullable=True),
    ForeignKeyConstraint(["company_id", "statement_id", "currency"],
                         ["bank_statement.company_id", "bank_statement.id", "bank_statement.currency"],
                         name="fk_bank_statement_line_statement"),
    ForeignKeyConstraint(["company_id", "party_id"], ["party.company_id", "party.id"],
                         name="fk_bank_statement_line_party"),
    UniqueConstraint("company_id", "id", name="uq_bank_statement_line_company_id"),
    UniqueConstraint("statement_id", "line_no", name="uq_bank_statement_line_no"),
    CheckConstraint(STATEMENT_LINE_STATUS, name="ck_bank_statement_line_status"),
    _signed("bank_statement_line", "amount"),
)

statement.info["owner"] = "bank"
statement.info["runtime"] = Runtime(insert=True, update=("status",))
statement_line.info["owner"] = "bank"
statement_line.info["runtime"] = Runtime(insert=True, update=("status",))

link = Table(
    "bank_line_link", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("statement_line_id", String(36), nullable=False),
    Column("currency", String(3), ForeignKey("currency.code"), nullable=False),
    Column("posting_id", String(36), nullable=False),
    Column("books_line_no", Integer, nullable=False),
    Column("allocated_amount", MoneyText, nullable=False),
    Column("clearance_date", Date, nullable=True),
    ForeignKeyConstraint(["company_id", "statement_line_id"],
                         ["bank_statement_line.company_id", "bank_statement_line.id"],
                         name="fk_bank_line_link_statement_line"),
    UniqueConstraint("company_id", "id", name="uq_bank_line_link_company_id"),
    UniqueConstraint("statement_line_id", "posting_id", "books_line_no",
                     name="uq_bank_line_link_allocation"),
    _signed("bank_line_link", "allocated_amount"),
)

run = Table(
    "bank_reconcile_run", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("account_id", String(36), nullable=False),
    Column("statement_id", String(36), nullable=False),
    Column("currency", String(3), ForeignKey("currency.code"), nullable=False),
    Column("statement_date", Date, nullable=False),
    Column("closing_balance", MoneyText, nullable=False),
    Column("difference", MoneyText, nullable=False),
    Column("operation_key", String(36), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "account_id"], ["account.company_id", "account.id"],
                         name="fk_bank_reconcile_run_account"),
    ForeignKeyConstraint(["company_id", "statement_id"],
                         ["bank_statement.company_id", "bank_statement.id"],
                         name="fk_bank_reconcile_run_statement"),
    UniqueConstraint("company_id", "id", name="uq_bank_reconcile_run_company_id"),
    UniqueConstraint("statement_id", name="uq_bank_reconcile_run_statement"),
    UniqueConstraint("operation_key", name="uq_bank_reconcile_run_operation_key"),
    _signed("bank_reconcile_run", "closing_balance"),
    _signed("bank_reconcile_run", "difference"),
)

link.info["owner"] = "bank"
link.info["runtime"] = Runtime(insert=True, delete=True)
run.info["owner"] = "bank"
run.info["runtime"] = Runtime(insert=True, delete=True)
