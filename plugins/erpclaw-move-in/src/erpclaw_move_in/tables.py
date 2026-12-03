"""Tables owned by the move-in plugin (prefix movein_). Only this plugin writes them.

Created by the plugin's own migration branch (`migrations/versions/`), to the
core books rules: every reference to a company-owned row is a composite key
with `company_id`. One batch is one committed file; one row is one data row
of such a file; one sign-off stands for each set of books. Amounts are plain
decimal text, never money columns: a file that moves no money leaves no row
in a money table. Insert only: nothing is updated or deleted.
"""
from sqlalchemy import (Boolean, CheckConstraint, Column, Date, DateTime, ForeignKey, ForeignKeyConstraint, Integer,
                        String, Table, Text, UniqueConstraint, false)

from erpclaw_core.db import APPEND, metadata

DECIMAL_TEXT = r"^-?[0-9]+(\.[0-9]+)?$"

BATCH_KINDS = "kind in ('customers','suppliers','items','open_invoices','open_bills','stock','balances','chart')"
ROW_KINDS = ("local_kind is null or local_kind in "
             "('customer','supplier','item','invoice','bill','stock','account')")
ROW_ROLES = "row_role is null or row_role in ('posted','check','equity')"


def _decimal(table: str, column: str, nullable: bool) -> CheckConstraint:
    """A plain-decimal check on a text amount: an optional minus, digits, an optional fraction."""
    rule = f"{column} ~ '{DECIMAL_TEXT}'"
    if nullable:
        rule = f"{column} is null or {rule}"
    return CheckConstraint(rule, name=f"ck_{table}_{column}_decimal")


batch = Table(
    "movein_batch", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("number", Integer, nullable=False),
    Column("kind", String(16), nullable=False),
    Column("file_name", String(200), nullable=False),
    Column("file_sha256", String(64), nullable=False),
    Column("source", String(20), nullable=False),
    Column("column_map", Text, nullable=True),
    Column("mode", String(8), nullable=True),
    Column("row_count", Integer, nullable=False),
    Column("object_count", Integer, nullable=False),
    Column("total", String(40), nullable=True),
    Column("debit", String(40), nullable=True),
    Column("credit", String(40), nullable=True),
    Column("plug", String(40), nullable=True),
    Column("income_to_equity", Boolean, nullable=False, server_default=false()),
    Column("voucher_number", String(30), nullable=True),
    Column("state", String(10), nullable=False, server_default="committed"),
    Column("batch_date", Date, nullable=False),
    Column("created_by", String(100), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("operation_key", String(36), nullable=True),
    UniqueConstraint("company_id", "id", name="uq_movein_batch_company_id"),
    UniqueConstraint("company_id", "number", name="uq_movein_batch_number"),
    UniqueConstraint("company_id", "file_sha256", name="uq_movein_batch_file"),
    UniqueConstraint("operation_key", name="uq_movein_batch_operation_key"),
    CheckConstraint("number >= 1", name="ck_movein_batch_number"),
    CheckConstraint(BATCH_KINDS, name="ck_movein_batch_kind"),
    CheckConstraint("source = 'spreadsheet'", name="ck_movein_batch_source"),
    CheckConstraint("mode is null or mode in ('add','replace')", name="ck_movein_batch_mode"),
    CheckConstraint("row_count >= 0", name="ck_movein_batch_row_count"),
    CheckConstraint("object_count >= 0", name="ck_movein_batch_object_count"),
    CheckConstraint("state = 'committed'", name="ck_movein_batch_state"),
    _decimal("movein_batch", "total", True),
    _decimal("movein_batch", "debit", True),
    _decimal("movein_batch", "credit", True),
    _decimal("movein_batch", "plug", True),
    info={"owner": "move_in", "runtime": APPEND},
)

batch_row = Table(
    "movein_row", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("batch_id", String(36), nullable=False),
    Column("row_no", Integer, nullable=False),
    Column("old_ref", String(200), nullable=True),
    Column("local_kind", String(12), nullable=True),
    Column("local_id", String(36), nullable=True),
    Column("label", String(200), nullable=True),
    Column("account_id", String(36), nullable=True),
    Column("debit", String(40), nullable=True),
    Column("credit", String(40), nullable=True),
    Column("row_role", String(8), nullable=True),
    ForeignKeyConstraint(["company_id", "batch_id"], ["movein_batch.company_id", "movein_batch.id"],
                         name="fk_movein_row_batch"),
    ForeignKeyConstraint(["company_id", "account_id"], ["account.company_id", "account.id"],
                         name="fk_movein_row_account"),
    UniqueConstraint("company_id", "id", name="uq_movein_row_company_id"),
    UniqueConstraint("batch_id", "row_no", name="uq_movein_row_batch_row"),
    CheckConstraint("row_no >= 2", name="ck_movein_row_row_no"),
    CheckConstraint(ROW_KINDS, name="ck_movein_row_local_kind"),
    CheckConstraint(ROW_ROLES, name="ck_movein_row_role"),
    _decimal("movein_row", "debit", True),
    _decimal("movein_row", "credit", True),
    info={"owner": "move_in", "runtime": APPEND},
)

signoff = Table(
    "movein_signoff", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("signed_on", Date, nullable=False),
    Column("moved", String(40), nullable=False),
    Column("journal_number", String(30), nullable=True),
    Column("journal_voucher_id", String(36), nullable=True),
    Column("created_by", String(100), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("operation_key", String(36), nullable=True),
    UniqueConstraint("company_id", "id", name="uq_movein_signoff_company_id"),
    UniqueConstraint("company_id", name="uq_movein_signoff_company"),
    UniqueConstraint("operation_key", name="uq_movein_signoff_operation_key"),
    _decimal("movein_signoff", "moved", False),
    info={"owner": "move_in", "runtime": APPEND},
)
