"""Tables owned by the currency plugin (prefix currency_). Only this plugin writes them.

Created by the plugin's own migration branch (`migrations/versions/`), to the
core books rules: every reference to a company-owned row is a composite key
with `company_id`; one rate per currency, company and day, strictly positive.
A later card for the same triple replaces the row.

A revaluation run keeps one run row and one row per revalued group (account,
party and currency): what the books held, the closing rate, what they hold
after, and the two postings. Signed amounts are debit less credit, as the
ledger reads them. Both are written once, by the run's card, and never changed.
"""
from sqlalchemy import CheckConstraint, Column, Date, ForeignKey, ForeignKeyConstraint, Integer, String, Table, \
    UniqueConstraint

from erpclaw_core.db import Money, Runtime, metadata, rate8_check

currency_rate = Table(
    "currency_rate", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("currency", String(3), ForeignKey("currency.code"), nullable=False),
    Column("rate_date", Date, nullable=False),
    Column("rate", Money, nullable=False),
    UniqueConstraint("company_id", "id", name="uq_currency_rate_company_id"),
    UniqueConstraint("company_id", "currency", "rate_date", name="uq_currency_rate_day"),
    CheckConstraint(rate8_check("rate"), name="ck_currency_rate_rate"),
    info={"owner": "currency", "runtime": Runtime(insert=True, update=("rate",))},
)

currency_revaluation_run = Table(
    "currency_revaluation_run", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("number", String(40), nullable=False),
    Column("as_of", Date, nullable=False),
    Column("reversal_date", Date, nullable=False),
    Column("posting_id", String(36), nullable=False),
    Column("reversal_posting_id", String(36), nullable=False),
    UniqueConstraint("company_id", "id", name="uq_currency_revaluation_run_company_id"),
    UniqueConstraint("company_id", "number", name="uq_currency_revaluation_run_number"),
    ForeignKeyConstraint(["company_id", "posting_id"], ["posting.company_id", "posting.id"],
                         name="fk_currency_revaluation_run_posting"),
    ForeignKeyConstraint(["company_id", "reversal_posting_id"], ["posting.company_id", "posting.id"],
                         name="fk_currency_revaluation_run_reversal"),
    CheckConstraint("reversal_date > as_of", name="ck_currency_revaluation_run_dates"),
    info={"owner": "currency", "runtime": Runtime(insert=True)},
)

currency_revaluation_line = Table(
    "currency_revaluation_line", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("run_id", String(36), nullable=False),
    Column("line_no", Integer, nullable=False),
    Column("account_id", String(36), nullable=False),
    Column("party_id", String(36), nullable=False),
    Column("currency", String(3), ForeignKey("currency.code"), nullable=False),
    Column("foreign_balance", Money, nullable=False),
    Column("old_books", Money, nullable=False),
    Column("closing_rate", Money, nullable=False),
    Column("new_books", Money, nullable=False),
    Column("difference", Money, nullable=False),
    Column("posting_id", String(36), nullable=False),
    Column("reversal_posting_id", String(36), nullable=False),
    UniqueConstraint("run_id", "line_no", name="uq_currency_revaluation_line_no"),
    UniqueConstraint("run_id", "account_id", "party_id", "currency", name="uq_currency_revaluation_line_group"),
    ForeignKeyConstraint(["company_id", "run_id"], ["currency_revaluation_run.company_id",
                                                    "currency_revaluation_run.id"],
                         name="fk_currency_revaluation_line_run"),
    ForeignKeyConstraint(["company_id", "account_id"], ["account.company_id", "account.id"],
                         name="fk_currency_revaluation_line_account"),
    ForeignKeyConstraint(["company_id", "party_id"], ["party.company_id", "party.id"],
                         name="fk_currency_revaluation_line_party"),
    ForeignKeyConstraint(["company_id", "posting_id"], ["posting.company_id", "posting.id"],
                         name="fk_currency_revaluation_line_posting"),
    ForeignKeyConstraint(["company_id", "reversal_posting_id"], ["posting.company_id", "posting.id"],
                         name="fk_currency_revaluation_line_reversal"),
    CheckConstraint("line_no > 0", name="ck_currency_revaluation_line_no"),
    CheckConstraint(rate8_check("closing_rate"), name="ck_currency_revaluation_line_rate"),
    CheckConstraint("difference::numeric <> 0", name="ck_currency_revaluation_line_difference"),
    info={"owner": "currency", "runtime": Runtime(insert=True)},
)

TABLES = (currency_rate, currency_revaluation_run, currency_revaluation_line)
