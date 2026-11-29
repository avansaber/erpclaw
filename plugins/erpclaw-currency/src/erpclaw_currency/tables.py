"""Tables owned by the currency plugin (prefix currency_). Only this plugin writes them.

Created by the plugin's own migration branch (`migrations/versions/`), to the
core books rules: every reference to a company-owned row is a composite key
with `company_id`; one rate per currency, company and day, strictly positive.
A later card for the same triple replaces the row.
"""
from sqlalchemy import CheckConstraint, Column, Date, ForeignKey, String, Table, UniqueConstraint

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

TABLES = (currency_rate,)
