"""Tables owned by the bank plugin (prefix bank_). Only this plugin writes them.

Created by the plugin's own migration branch (`migrations/versions/`), to the
core books rules: every reference to a company-owned row is a composite key
with `company_id`; one GL account serves at most one bank account; one live
use of an IBAN per company. A statement is one imported file, or one feed
import, for one bank account; its lines carry the statement's currency
through their key. Statement money is signed (deposits positive, withdrawals
negative), so its columns carry the currency's scale check and no sign check.
"""
from sqlalchemy import (Boolean, CheckConstraint, Column, Date, DateTime, ForeignKey, ForeignKeyConstraint, Index,
                        Integer, String, Table, Text, UniqueConstraint, text)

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

STATEMENT_FORMATS = "format in ('csv','ofx','qbo','feed')"
STATEMENT_STATUS = "status in ('draft','reconciled','cancelled')"
STATEMENT_LINE_STATUS = "status in ('unmatched','matched')"
PAIR_KINDS = "pair_kind in ('equal','group','far','named','part','entry')"
RULE_TEXT_MATCH = "text_match in ('contains','not_contains','regex')"
RULE_DIRECTION = "direction in ('in','out','any')"
RULE_ENTRY_KIND = "entry_kind in ('expense','transfer','payment')"
RULE_PRIORITY = "priority >= 1"
RULE_MIN_MAX = ("min_amount IS NULL OR max_amount IS NULL "
                "OR CAST(min_amount AS NUMERIC) <= CAST(max_amount AS NUMERIC)")


def _signed(table: str, column: str) -> CheckConstraint:
    """A signed money column's only check: the currency's exact scale."""
    return CheckConstraint(scale_check(column, "currency"), name=f"ck_{table}_{column}_scale")


def _bound(table: str, column: str) -> CheckConstraint:
    """A rule bound: a plain decimal of at most 2 places, never negative."""
    return CheckConstraint(rf"{column} ~ '^(0|[1-9][0-9]*)(\.[0-9]{{1,2}})?$'",
                           name=f"ck_{table}_{column}")


statement = Table(
    "bank_statement", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("account_id", String(36), nullable=False),
    Column("name", String(200), nullable=False),
    Column("format", String(4), nullable=False),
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
    Column("feed_line_id", String(200), nullable=True),
    # when the line came in; empty: the time of its statement
    Column("added_at", DateTime(timezone=True), nullable=True),
    # a person said that this line is the same as that one (it came twice); empty: it is its own line
    Column("same_as_line_id", String(36), nullable=True),
    ForeignKeyConstraint(["company_id", "statement_id", "currency"],
                         ["bank_statement.company_id", "bank_statement.id", "bank_statement.currency"],
                         name="fk_bank_statement_line_statement"),
    ForeignKeyConstraint(["company_id", "party_id"], ["party.company_id", "party.id"],
                         name="fk_bank_statement_line_party"),
    ForeignKeyConstraint(["company_id", "same_as_line_id"],
                         ["bank_statement_line.company_id", "bank_statement_line.id"],
                         name="fk_bank_statement_line_same_as"),
    UniqueConstraint("company_id", "id", name="uq_bank_statement_line_company_id"),
    UniqueConstraint("statement_id", "line_no", name="uq_bank_statement_line_no"),
    CheckConstraint(STATEMENT_LINE_STATUS, name="ck_bank_statement_line_status"),
    _signed("bank_statement_line", "amount"),
    Index("ix_bank_statement_line_feed", "company_id", "feed_line_id"),
)

statement.info["owner"] = "bank"
statement.info["runtime"] = Runtime(insert=True, update=("status", "line_count", "total_amount", "statement_date"),
                                       delete=True)
statement_line.info["owner"] = "bank"
statement_line.info["runtime"] = Runtime(insert=True, update=("status", "same_as_line_id"), delete=True)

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
    # how the pair was made: equal, group, far (by the engine), named, part (by a person), entry (an entry from
    # the bank line); empty: a pair of the earlier rule
    Column("pair_kind", String(8), nullable=True),
    ForeignKeyConstraint(["company_id", "statement_line_id"],
                         ["bank_statement_line.company_id", "bank_statement_line.id"],
                         name="fk_bank_line_link_statement_line"),
    UniqueConstraint("company_id", "id", name="uq_bank_line_link_company_id"),
    UniqueConstraint("statement_line_id", "posting_id", "books_line_no",
                     name="uq_bank_line_link_allocation"),
    _signed("bank_line_link", "allocated_amount"),
    CheckConstraint(PAIR_KINDS, name="ck_bank_line_link_pair_kind"),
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
    # books lines up to start_day, entered before start_at, count as seen (found at the first closing)
    Column("start_day", Date, nullable=True),
    Column("start_at", DateTime(timezone=True), nullable=True),
    # bank lines that came in after this time do not count for this closing; empty: a closing of the earlier
    # rule
    Column("lines_to", DateTime(timezone=True), nullable=True),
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
# an undo leaves a closing alone; only the action that opens a closing again deletes one
run.info["runtime"] = Runtime(insert=True, delete=True)

old_item = Table(
    "bank_old_item", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("account_id", String(36), nullable=False),
    Column("currency", String(3), ForeignKey("currency.code"), nullable=False),
    Column("day", Date, nullable=False),
    Column("number", Text, nullable=True),
    Column("amount", MoneyText, nullable=False),
    # set: a books line that was not at the bank on the start day; empty: a check from before the start
    Column("posting_id", String(36), nullable=True),
    Column("books_line_no", Integer, nullable=True),
    Column("operation_key", String(36), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "account_id"], ["account.company_id", "account.id"],
                         name="fk_bank_old_item_account"),
    UniqueConstraint("company_id", "id", name="uq_bank_old_item_company_id"),
    UniqueConstraint("operation_key", name="uq_bank_old_item_operation_key"),
    CheckConstraint("(posting_id IS NULL) = (books_line_no IS NULL)", name="ck_bank_old_item_books_line"),
    _signed("bank_old_item", "amount"),
)

# Two books lines that a person set against each other. A line is (posting_id, books_line_no); an old item is
# its own id with line 0.
set_against = Table(
    "bank_set_against", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("account_id", String(36), nullable=False),
    Column("posting_id_a", String(36), nullable=False),
    Column("books_line_no_a", Integer, nullable=False),
    Column("posting_id_b", String(36), nullable=False),
    Column("books_line_no_b", Integer, nullable=False),
    Column("operation_key", String(36), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "account_id"], ["account.company_id", "account.id"],
                         name="fk_bank_set_against_account"),
    UniqueConstraint("company_id", "id", name="uq_bank_set_against_company_id"),
    UniqueConstraint("company_id", "posting_id_a", "books_line_no_a", name="uq_bank_set_against_a"),
    UniqueConstraint("company_id", "posting_id_b", "books_line_no_b", name="uq_bank_set_against_b"),
    UniqueConstraint("operation_key", name="uq_bank_set_against_operation_key"),
)

old_item.info["owner"] = "bank"
old_item.info["runtime"] = Runtime(insert=True)
set_against.info["owner"] = "bank"
set_against.info["runtime"] = Runtime(insert=True, delete=True)

rule = Table(
    "bank_rule", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("name", String(60), nullable=False),
    Column("priority", Integer, nullable=False),
    Column("active", Boolean, nullable=False, server_default="true"),
    Column("text_match", String(12), nullable=False, server_default="contains"),
    Column("text", String(200), nullable=True),
    Column("min_amount", String(40), nullable=True),
    Column("max_amount", String(40), nullable=True),
    Column("direction", String(3), nullable=False, server_default="any"),
    Column("entry_kind", String(10), nullable=False),
    Column("account_id", String(36), nullable=True),
    Column("party_id", String(36), nullable=True),
    Column("memo", String(200), nullable=False, server_default=text("''")),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "account_id"], ["account.company_id", "account.id"],
                         name="fk_bank_rule_account"),
    ForeignKeyConstraint(["company_id", "party_id"], ["party.company_id", "party.id"],
                         name="fk_bank_rule_party"),
    UniqueConstraint("company_id", "id", name="uq_bank_rule_company_id"),
    UniqueConstraint("company_id", "name", name="uq_bank_rule_name"),
    UniqueConstraint("company_id", "priority", name="uq_bank_rule_priority"),
    CheckConstraint(RULE_TEXT_MATCH, name="ck_bank_rule_text_match"),
    _bound("bank_rule", "min_amount"),
    _bound("bank_rule", "max_amount"),
    CheckConstraint(RULE_MIN_MAX, name="ck_bank_rule_min_max"),
    CheckConstraint(RULE_DIRECTION, name="ck_bank_rule_direction"),
    CheckConstraint(RULE_ENTRY_KIND, name="ck_bank_rule_entry_kind"),
    CheckConstraint(RULE_PRIORITY, name="ck_bank_rule_priority"),
)

rule.info["owner"] = "bank"
rule.info["runtime"] = Runtime(insert=True, update=("active", "text_match", "text", "min_amount",
                                                    "max_amount", "direction", "entry_kind",
                                                    "account_id", "party_id", "memo"))
